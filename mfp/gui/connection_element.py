"""
connection_element.py -- connection between elements

Copyright (c) Bill Gribble <grib@billgribble.com>
"""

import asyncio
from abc import ABCMeta, abstractmethod

from flopsy import Store, mutates, saga

from mfp import log
from mfp.gui_main import MFPGUI

from .backend_interfaces import BackendInterface
from .base_element import BaseElement, ParamInfo
from .modes.connection import ConnectionMode


class ConnectionElementImpl(BackendInterface, metaclass=ABCMeta):
    @abstractmethod
    def redraw(self):
        pass


class ConnectionElement(BaseElement):
    display_type = "connection"
    store_type = "ConnectionElement"

    LINE_WIDTH = 1.5

    # FIXME object state elements should be object types
    store_attrs = {
        **BaseElement.store_attrs,
        "rotation": ParamInfo(label="Rotation", param_type=float, sync=ParamInfo.SYNC_LOCAL),
        "dashed": ParamInfo(label="Dashed", param_type=bool, sync=ParamInfo.SYNC_CUSTOM),
        "obj_1": ParamInfo(label="From object", param_type=int, sync=ParamInfo.SYNC_CUSTOM),
        "port_1": ParamInfo(label="From port", param_type=int, sync=ParamInfo.SYNC_CUSTOM),
        "obj_2": ParamInfo(label="To object", param_type=int, sync=ParamInfo.SYNC_CUSTOM),
        "port_2": ParamInfo(label="To port", param_type=int, sync=ParamInfo.SYNC_CUSTOM),
        "snoop": ParamInfo(label="Snoop messages", param_type=bool, sync=ParamInfo.SYNC_CUSTOM),
    }

    def __init__(self, window, position_x, position_y, **kwargs):
        self.obj_1 = kwargs.get("obj_1")
        self.port_1 = kwargs.get("port_1")
        self.obj_2 = kwargs.get("obj_2")
        self.port_2 = kwargs.get("port_2")
        self.width = None
        self.height = None
        self.rotation = kwargs.get("rotation", 0.0)
        self.dashed = kwargs.get("dashed", False)
        self.dsp_connect = False
        self.snoop = kwargs.get("snoop", False)

        super().__init__(window, position_x, position_y, **kwargs)

    @classmethod
    def get_backend(cls, backend_name):
        return ConnectionElementImpl.get_backend(backend_name)

    @classmethod
    def build(cls, window, *args, **kwargs):
        backend = cls.get_backend(MFPGUI().backend_name)
        obj_1 = kwargs.get("obj_1")
        px, py = obj_1.get_position() if obj_1 is not None else (0, 0)
        id_arg = kwargs.get("id", None)
        undoable = kwargs.get("undoable", True)

        connection = backend(
            window,
            px,
            py,
            id=id_arg,
            undoable=undoable,
            obj_1=obj_1,
            port_1=kwargs.get("port_1"),
            obj_2=kwargs.get("obj_2"),
            port_2=kwargs.get("port_2"),
            dashed=kwargs.get("dashed", False),
            snoop=kwargs.get("snoop", False),
            rotation=kwargs.get("rotation", 0.0),
        )
        scope = getattr(obj_1, "undo_scope", None) if obj_1 is not None else None
        if scope is None and connection.obj_2 is not None:
            scope = getattr(connection.obj_2, "undo_scope", None)
        if scope is not None:
            connection._undo_scope = scope

        return connection

    async def connect(self, obj_1=None, port_1=None, obj_2=None, port_2=None, dashed=None):
        if self._undo_scope is None:
            source = obj_1 if obj_1 is not None else getattr(self, "obj_1", None)
            target = obj_2 if obj_2 is not None else getattr(self, "obj_2", None)
            scope = getattr(source, "undo_scope", None) if source is not None else None
            if scope is None and target is not None:
                scope = getattr(target, "undo_scope", None)
            if scope is not None:
                self._undo_scope = scope
        manager = getattr(self.app_window, "undo_manager", None)
        if manager is None:
            await self._connect(obj_1, port_1, obj_2, port_2, dashed)
            return
        async with manager.atom("Make connection", scope=self):
            await self._connect(obj_1, port_1, obj_2, port_2, dashed)

    async def _connect(self, obj_1=None, port_1=None, obj_2=None, port_2=None, dashed=None):
        if obj_1 is None:
            obj_1 = self.obj_1

        if obj_2 is None:
            obj_2 = self.obj_2

        if port_1 is None:
            port_1 = self.port_1

        if port_2 is None:
            port_2 = self.port_2

        if dashed is None:
            dashed = self.dashed

        await self.dispatch_setter("obj_1", obj_1)
        await self.dispatch_setter("port_1", port_1)
        await self.dispatch_setter("obj_2", obj_2)
        await self.dispatch_setter("port_2", port_2)
        await self.dispatch_setter("dashed", dashed)

        if obj_1.layer and obj_1.layer != self.layer:
            await self.dispatch_setter("layer", obj_1.layer)

        await self.dispatch_setter("position_z", obj_1.position_z)

        if port_1 in obj_1.dsp_outlets:
            self.dsp_connect = True
        self.redraw()

    def _request_endpoint_sync(self, *endpoints):
        seen = set()
        for endpoint in endpoints:
            if endpoint is None or endpoint in seen:
                continue
            seen.add(endpoint)
            if getattr(endpoint, "obj_id", None) is not None:
                endpoint.request_sync()

    async def _wait_endpoint_ready(self, endpoint):
        if endpoint is None:
            return
        event = getattr(endpoint, "obj_ready_event", None)
        if event is None or getattr(endpoint, "obj_ready", True):
            return
        try:
            await asyncio.wait_for(event.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            log.warning("[connection] timed out waiting for endpoint recreation")

    @saga("obj_1", "port_1", "obj_2", "port_2", "dashed", "snoop")
    async def sync_connection_info(self, action, state_diff, previous):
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

        old_obj_1 = state_diff.get("obj_1", (None, self.obj_1))[0]
        self._request_endpoint_sync(old_obj_1, self.obj_1)
        yield None

    @saga("obj_1", "port_1", "obj_2", "port_2", "dashed")
    async def restore_connection(self, action, state_diff, previous):
        if action.type_name != self.RESTORE_STATE:
            yield None
            return
        trigger = action.payload.get("trigger")
        if trigger is None or trigger.type_name not in ("UNDO", "REDO"):
            yield None
            return
        trigger_action = action.payload.get("action")

        if (
            trigger.type_name == "UNDO"
            and trigger_action is not None
            and trigger_action.type_name == Store.STORE_DELETE
        ):
            # Undoing a STORE_DELETE recreates the connection. The recorded
            # state_diff has (restored_state, None), so there is no previous
            # connection to disconnect; only connect the restored one.
            old_obj_1 = old_port_1 = old_obj_2 = old_port_2 = None
            old_dashed = True
            new_obj_1 = self.obj_1
            new_port_1 = self.port_1
            new_obj_2 = self.obj_2
            new_port_2 = self.port_2
            new_dashed = self.dashed
        else:
            def old(attr):
                if attr in state_diff:
                    return state_diff[attr][0]
                return getattr(self, attr)

            def new(attr):
                if attr in state_diff:
                    return state_diff[attr][1]
                return getattr(self, attr)

            old_obj_1 = old("obj_1")
            old_port_1 = old("port_1")
            old_obj_2 = old("obj_2")
            old_port_2 = old("port_2")
            old_dashed = old("dashed")
            new_obj_1 = new("obj_1")
            new_port_1 = new("port_1")
            new_obj_2 = new("obj_2")
            new_port_2 = new("port_2")
            new_dashed = new("dashed")

        if old_obj_1 and old_obj_1 is not new_obj_1:
            if self in old_obj_1.connections_out:
                old_obj_1.connections_out.remove(self)
        if old_obj_2 and old_obj_2 is not new_obj_2:
            if self in old_obj_2.connections_in:
                old_obj_2.connections_in.remove(self)
        if new_obj_1 and self not in new_obj_1.connections_out:
            new_obj_1.connections_out.append(self)
        if new_obj_2 and self not in new_obj_2.connections_in:
            new_obj_2.connections_in.append(self)

        await self._wait_endpoint_ready(new_obj_1)
        await self._wait_endpoint_ready(new_obj_2)

        old_connected = (
            old_obj_1 is not None
            and old_obj_2 is not None
            and old_port_1 is not None
            and old_port_2 is not None
            and not old_dashed
        )
        new_connected = (
            new_obj_1 is not None
            and new_obj_2 is not None
            and new_port_1 is not None
            and new_port_2 is not None
            and not new_dashed
        )

        # The GUI ConnectionElement is already being restored here; do not ask
        # the main process to create/delete GUI connections in response.
        if old_connected and old_obj_1.obj_id is not None and old_obj_2.obj_id is not None:
            await MFPGUI().mfp.disconnect(
                old_obj_1.obj_id,
                old_port_1,
                old_obj_2.obj_id,
                old_port_2,
                show_gui=False,
            )
        if new_connected and new_obj_1.obj_id is not None and new_obj_2.obj_id is not None:
            await MFPGUI().mfp.connect(
                new_obj_1.obj_id,
                new_port_1,
                new_obj_2.obj_id,
                new_port_2,
                show_gui=False,
            )

        if new_obj_1 is not None:
            self.dsp_connect = new_port_1 in getattr(new_obj_1, "dsp_outlets", [])
        else:
            self.dsp_connect = False
        yield None

    def _cancel_connection_modes(self):
        for mode in list(self.app_window.input_mgr.minor_modes):
            if isinstance(mode, ConnectionMode) and mode.connection == self:
                mode.connection = None
                self.app_window.input_mgr.disable_minor_mode(mode)

    @saga("dashed")
    async def reenable_connection(self, action, state_diff, previous):
        """
        SET_DASHED (False) is dispatched when we commit a connection
        to reverse that we need to recreate the input mode
        """
        if action.type_name != "RESTORE_STATE":
            return

        trigger = action.payload.get("trigger").type_name

        if "dashed" not in state_diff:
            yield None
            return

        if trigger == "UNDO" and state_diff.get("dashed")[0] is False and self.dashed:
            self._cancel_connection_modes()
            m = ConnectionMode(self.app_window, self.obj_1)
            m.source_port = self.port_1
            m.dest_obj = self.obj_2
            m.dest_port = self.port_2
            m.connection = self
            self.app_window.input_mgr.enable_minor_mode(m)
        elif trigger == "REDO" and state_diff.get("dashed")[1] is False and not self.dashed:
            self._cancel_connection_modes()

    async def delete(self, delete_obj=True, **kwargs):
        if self.obj_state == self.OBJ_DELETED:
            return
        source = self.obj_1
        self._cancel_connection_modes()

        await super().delete(**kwargs)
        if (
            delete_obj
            and not self.dashed
            and self.obj_1
            and self.obj_2
            and self.obj_1.obj_id is not None
            and self.obj_2.obj_id is not None
        ):
            await MFPGUI().mfp.disconnect(
                self.obj_1.obj_id,
                self.port_1,
                self.obj_2.obj_id,
                self.port_2,
                show_gui=False,
            )
        if self.obj_1 and self in self.obj_1.connections_out:
            self.obj_1.connections_out.remove(self)
        if self.obj_2 and self in self.obj_2.connections_in:
            self.obj_2.connections_in.remove(self)

        self.obj_1 = None
        self.obj_2 = None
        self._request_endpoint_sync(source)

    def corners(self):
        if self.obj_1 and self.obj_2:
            p1 = self.obj_1.port_center(BaseElement.PORT_OUT, self.port_1)
            p2 = self.obj_2.port_center(BaseElement.PORT_IN, self.port_2)
            return [p1, p2]
        return None
