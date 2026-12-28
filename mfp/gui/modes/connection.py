#! /usr/bin/env python
"""
connection.py: ConnectionMode minor mode

Copyright (c) 2010 Bill Gribble <grib@billgribble.com>
"""

from mfp import log
from mfp.gui_main import MFPGUI

from ..base_element import BaseElement
from ..input_mode import InputMode


class ConnectionMode(InputMode):
    def __init__(self, window, endpoint, connect_rev=False):
        self.manager = window.input_mgr
        self.window = window
        self.reverse = connect_rev

        self.connection = None
        self.select_cbid = None

        self.source_obj = None
        self.source_port = 0
        self.dest_obj = None
        self.dest_port = 0

        if self.reverse:
            self.dest_obj = endpoint
        else:
            self.source_obj = endpoint

        InputMode.__init__(self, "Connect")

        self.select_cbid = None
        self.remove_cbid = None
        self._listen()

    def _listen(self):
        if self.select_cbid is None:
            self.select_cbid = self.window.signal_listen("select", self.select_cb)
        if self.remove_cbid is None:
            self.remove_cbid = self.window.signal_listen("remove", self.remove_cb)

    def _unlisten(self):
        if self.select_cbid is not None:
            self.window.signal_unlisten(self.select_cbid)
            self.select_cbid = None
        if self.remove_cbid is not None:
            self.window.signal_unlisten(self.remove_cbid)
            self.remove_cbid = None

    def enable(self):
        super().enable()
        self._listen()

    def suspend(self):
        # Zone change: keep the tentative connection alive and restore
        # signal subscriptions when this mode becomes active again.
        self._unlisten()
        return super().disable()

    @classmethod
    def init_bindings(cls):
        cls.bind(
            "connect-accept",
            cls.make_connection,
            "Accept connection",
            "RET",
            menupath="Context > |Accept connection",
        )
        cls.bind(
            "connect-abort",
            cls.abort_connection,
            "Discard connection",
            "ESC",
            menupath="Context > |Discard connection",
        )

        cls.bind("connect-port", cls.get_port_key, "Enter port to connect", "C-p")
        cls.bind("connect-port-0", lambda mode: mode.set_port_key(0), "Connect port 0", "0")
        cls.bind("connect-port-1", lambda mode: mode.set_port_key(1), "Connect port 1", "1")
        cls.bind("connect-port-2", lambda mode: mode.set_port_key(2), "Connect port 2", "2")
        cls.bind("connect-port-3", lambda mode: mode.set_port_key(3), "Connect port 3", "3")
        cls.bind("connect-port-4", lambda mode: mode.set_port_key(4), "Connect port 4", "4")
        cls.bind("connect-port-5", lambda mode: mode.set_port_key(5), "Connect port 5", "5")
        cls.bind("connect-port-6", lambda mode: mode.set_port_key(6), "Connect port 6", "6")
        cls.bind("connect-port-7", lambda mode: mode.set_port_key(7), "Connect port 7", "7")
        cls.bind("connect-port-8", lambda mode: mode.set_port_key(8), "Connect port 8", "8")
        cls.bind("connect-port-9", lambda mode: mode.set_port_key(9), "Connect port 9", "9")

    async def update_connection(self):
        from ..connection_element import ConnectionElement

        if self.source_obj is None or self.dest_obj is None:
            if self.connection:
                log.debug("[mode] update deleting connection")
                await self.connection.delete()
                self.connection = None
            return True
        async with self.window.undo_manager.atom(
            "Make connection", scope=self.source_obj or self.connection
        ):
            if self.connection is None or self.connection.obj_state == BaseElement.OBJ_DELETED:
                self.connection = ConnectionElement.build(
                    self.window,
                    obj_1=self.source_obj,
                    port_1=self.source_port,
                    obj_2=self.dest_obj,
                    port_2=self.dest_port,
                    dashed=True,
                )
                await self.connection.connect()
                self.window.register(self.connection)
                self.source_obj.connections_out.append(self.connection)
                self.dest_obj.connections_in.append(self.connection)
            else:
                if self.connection.obj_1 and self.connection.obj_1 != self.source_obj:
                    if self.connection in self.connection.obj_1.connections_out:
                        self.connection.obj_1.connections_out.remove(self.connection)
                    self.source_obj.connections_out.append(self.connection)

                if self.connection.obj_2 and self.connection.obj_2 != self.dest_obj:
                    if self.connection in self.connection.obj_2.connections_in:
                        self.connection.obj_2.connections_in.remove(self.connection)
                    self.dest_obj.connections_in.append(self.connection)

                await self.connection.dispatch_setter("obj_1", self.source_obj)
                await self.connection.dispatch_setter("obj_2", self.dest_obj)
                await self.connection.dispatch_setter("port_1", self.source_port)
                await self.connection.dispatch_setter("port_2", self.dest_port)

        await self.connection.draw()
        if self.source_obj is not None:
            self.source_obj.request_sync()

    async def select(self, obj):
        if not obj.editable:
            return

        if self.reverse:
            if self.dest_obj is not None and obj and self.dest_obj != obj:
                self.source_obj = obj
        else:
            if self.source_obj is not None and obj and self.source_obj != obj:
                self.dest_obj = obj

        await self.update_connection()

    async def select_cb(self, window, signal, obj):
        await self.select(obj)

    def remove_cb(self, window, signal, obj):
        if obj is self.connection:
            self.connection = None
        elif obj is self.dest_obj:
            self.dest_obj = None
            if self.reverse:
                self.manager.disable_minor_mode(self)
        elif obj is self.source_obj:
            self.source_obj = None
            if not self.reverse:
                self.manager.disable_minor_mode(self)

    async def disable(self):
        self._unlisten()

        if self.connection:
            await self.connection.delete()
            self.connection = None

    async def get_port_key(self):
        async def callback(txt):
            await self.set_port_key(int(txt))

        if (self.dest_obj is not None) or (
            self.window.selected and self.window.selected[0] != self.source_obj
        ):
            dirspec = "destination input"
        else:
            dirspec = "source output"

        await self.window.cmd_get_input(f"Enter {dirspec} port:", callback)
        return True

    async def make_connection(self):
        # are both ends selected?
        if self.reverse and self.source_obj is None and self.window.selected:
            self.source_obj = self.window.selected[0]

        if not self.reverse and self.dest_obj is None and self.window.selected:
            self.dest_obj = self.window.selected[0]

        if (
            self.source_obj
            and self.dest_obj
            and self.connection
            and self.connection.obj_state != BaseElement.OBJ_DELETED
        ):
            if await MFPGUI().mfp.connect(
                self.source_obj.obj_id,
                self.source_port,
                self.dest_obj.obj_id,
                self.dest_port,
                show_gui=False,
            ):
                async with self.window.undo_manager.atom(
                    "Accept connection", scope=self.connection
                ):
                    await self.connection.dispatch_setter("dashed", False)

                if self.connection not in self.source_obj.connections_out:
                    self.source_obj.connections_out.append(self.connection)
                if self.connection not in self.dest_obj.connections_in:
                    self.dest_obj.connections_in.append(self.connection)
                await self.connection.draw()
                self.source_obj.request_sync()
                self.connection = None
            else:
                log.debug("ConnectionMode: Cannot make connection")

        self.manager.disable_minor_mode(self)
        return True

    def abort_connection(self):
        log.debug("ConnectionMode: Aborting connection")
        self.manager.disable_minor_mode(self)
        return True

    async def set_port_key(self, portnum):
        if self.reverse:
            if (
                self.source_obj is None
                and self.window.selected
                and self.window.selected[0] != self.dest_obj
            ):
                self.source_obj = self.window.selected[0]

            if self.source_obj is not None:
                self.source_port = max(0, min(portnum, self.source_obj.num_outlets - 1))
            else:
                self.dest_port = max(0, min(portnum, self.dest_obj.num_inlets - 1))
        else:
            if (
                self.dest_obj is None
                and self.window.selected
                and self.window.selected[0] != self.source_obj
            ):
                self.dest_obj = self.window.selected[0]

            if self.dest_obj is not None:
                self.dest_port = max(0, min(portnum, self.dest_obj.num_inlets - 1))
            else:
                self.source_port = max(0, min(portnum, self.source_obj.num_outlets - 1))
        await self.update_connection()
        return True
