from unittest import IsolatedAsyncioTestCase

from flopsy.store import Store

import mfp.gui.base_element as base_element_module
import mfp.gui.modes.patch_edit  # noqa: F401 - break connection_element import cycle
from mfp.gui.connection_element import ConnectionElement
from mfp.gui.undo_history import UndoableStore, UndoHistory, UndoManager, UndoScope
from mfp.gui_main import MFPGUI

_MISSING = object()


class FakeColor:
    pass


class FakeColorDB:
    def find(self, *args, **kwargs):
        return FakeColor()


class TestScope(UndoScope):
    pass


class FakeEndpoint(UndoableStore):
    store_type = "ConnectionRestoreEndpoint"
    store_attrs = ["name"]

    def __init__(self, name="", obj_id=None, **kwargs):
        self.name = name
        self.sync_requests = 0
        super().__init__(**kwargs)
        self.obj_id = obj_id
        self.connections_out = []
        self.connections_in = []
        self.dsp_outlets = [0]
        self.position_z = 0
        self.layer = None

    def get_position(self):
        return (0, 0)

    def request_sync(self, deferred=False):
        self.sync_requests += 1

    def synced_params(self):
        return {
            "name": self.name,
            "obj_id": self.obj_id,
            "connection_info": [c.synced_params() for c in self.connections_out],
        }


class FakeMFP:
    def __init__(self):
        self.calls = []
        self.kwargs_calls = []

    async def connect(self, *args, **kwargs):
        self.calls.append(("connect",) + args)
        self.kwargs_calls.append(("connect", kwargs))

    async def disconnect(self, *args, **kwargs):
        self.calls.append(("disconnect",) + args)
        self.kwargs_calls.append(("disconnect", kwargs))


class FakeInputMgr:
    def __init__(self):
        self.minor_modes = []

    def enable_minor_mode(self, mode):
        if mode in self.minor_modes:
            self.minor_modes.remove(mode)
        self.minor_modes.insert(0, mode)

    def disable_minor_mode(self, mode):
        if mode in self.minor_modes:
            self.minor_modes.remove(mode)


class FakeAppWin:
    def __init__(self):
        self.input_mgr = FakeInputMgr()
        self.registered = []
        self._next_listener = 1

    def signal_listen(self, *args, **kwargs):
        listener_id = self._next_listener
        self._next_listener += 1
        return listener_id

    def signal_unlisten(self, *args, **kwargs):
        return None

    def register(self, obj):
        if obj not in self.registered:
            self.registered.append(obj)

    def unregister(self, obj):
        if obj in self.registered:
            self.registered.remove(obj)


class ConnectionRestoreTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        Store.setup_asyncio()
        self.old_color_db = base_element_module.ColorDB
        base_element_module.ColorDB = FakeColorDB

        self.gui = MFPGUI()
        self.saved_gui = {}
        for attr in ("style_defaults", "style_vars", "backend_name", "mfp", "appwin"):
            self.saved_gui[attr] = getattr(self.gui, attr, _MISSING)
        self.fake_mfp = FakeMFP()
        self.appwin = FakeAppWin()
        self.gui.style_defaults = {}
        self.gui.style_vars = {}
        self.gui.backend_name = "imgui"
        self.gui.mfp = self.fake_mfp
        self.gui.appwin = self.appwin

        self.scope = TestScope()
        self.manager = UndoManager(active_scope_provider=lambda: self.scope)
        self.hist = self.manager.history_for(self.scope)
        self.hist.reset()
        self.restored_connections = []

        class TestConnection(ConnectionElement):
            store_type = "ConnectionRestoreTestConnection"

        self.conn_cls = TestConnection

        def conn_factory(**kwargs):
            conn = self.conn_cls(
                self.window,
                kwargs.get("position_x", 0),
                kwargs.get("position_y", 0),
                id=kwargs.get("id"),
                undoable=False,
            )
            self.restored_connections.append(conn)
            return conn

        self.conn_factory = conn_factory
        self.manager.monitor(self.conn_cls, factory=conn_factory)

        self.e1 = FakeEndpoint("from", obj_id=10, id="e1")
        self.e2 = FakeEndpoint("to", obj_id=11, id="e2")
        await self.e1.store_initialized()
        await self.e2.store_initialized()
        self.e1.undo_scope = self.scope
        self.e2.undo_scope = self.scope

        class Win:
            undo_manager = self.manager
            input_mgr = self.appwin.input_mgr

        self.window = Win()
        self.window.signal_listen = self.appwin.signal_listen
        self.window.signal_unlisten = self.appwin.signal_unlisten

    async def asyncTearDown(self):
        await Store.drain_tasks()
        self.manager.drop_scope(self.scope)
        if self.conn_cls in UndoableStore.undoable_store_types:
            UndoableStore.undoable_store_types.remove(self.conn_cls)
        base_element_module.ColorDB = self.old_color_db
        for attr, value in self.saved_gui.items():
            if value is _MISSING:
                if hasattr(self.gui, attr):
                    delattr(self.gui, attr)
            else:
                setattr(self.gui, attr, value)

    async def _undo(self):
        await self.hist.dispatch_action(UndoHistory.UNDO)
        await Store.drain_tasks()

    async def _redo(self):
        await self.hist.dispatch_action(UndoHistory.REDO)
        await Store.drain_tasks()

    async def _make_connection(self, dashed=False):
        async with self.hist.atom("Make connection"):
            conn = self.conn_cls(
                self.window,
                0,
                0,
                obj_1=self.e1,
                port_1=0,
                obj_2=self.e2,
                port_2=0,
                dashed=dashed,
            )
            await conn.store_initialized()
            conn._undo_scope = self.scope
            self.e1.connections_out.append(conn)
            self.e2.connections_in.append(conn)
        await Store.drain_tasks()
        return conn

    async def test_connection_build_captures_initial_state(self):
        old_get_backend = ConnectionElement.get_backend
        ConnectionElement.get_backend = classmethod(
            lambda cls, backend_name: self.conn_cls
        )
        try:
            conn = ConnectionElement.build(
                self.window,
                obj_1=self.e1,
                port_1=0,
                obj_2=self.e2,
                port_2=0,
                dashed=True,
                undoable=False,
            )
        finally:
            ConnectionElement.get_backend = old_get_backend
        await conn.store_initialized()

        self.assertIs(conn.obj_1, self.e1)
        self.assertEqual(conn.port_1, 0)
        self.assertIs(conn.obj_2, self.e2)
        self.assertEqual(conn.port_2, 0)
        self.assertTrue(conn.dashed)

    async def test_connection_create_undo_redo_syncs_main_and_lists(self):
        conn = await self._make_connection()
        self.assertEqual(len(self.hist.history), 3)
        self.assertEqual(self.hist.next_undo_label(), "Make connection")
        self.assertIs(conn.obj_1, self.e1)
        self.assertIs(conn.obj_2, self.e2)

        await self._undo()
        self.assertEqual(self.fake_mfp.calls, [("disconnect", 10, 0, 11, 0)])
        self.assertNotIn(conn, self.e1.connections_out)
        self.assertNotIn(conn, self.e2.connections_in)

        self.fake_mfp.calls.clear()
        await self._redo()
        self.assertEqual(self.fake_mfp.calls, [("connect", 10, 0, 11, 0)])
        restored = Store.find_store(conn.store_id())
        self.assertIsNotNone(restored)
        self.assertEqual(restored.store_id(), conn.store_id())
        self.assertIs(restored.obj_1, self.e1)
        self.assertIs(restored.obj_2, self.e2)
        self.assertIn(restored, self.e1.connections_out)
        self.assertIn(restored, self.e2.connections_in)

    async def test_dashed_connection_create_undo_redo_does_not_connect_main(self):
        conn = await self._make_connection(dashed=True)

        await self._undo()
        self.assertEqual(self.fake_mfp.calls, [])
        self.assertNotIn(conn, self.e1.connections_out)
        self.assertNotIn(conn, self.e2.connections_in)

        await self._redo()
        self.assertEqual(self.fake_mfp.calls, [])
        restored = Store.find_store(conn.store_id())
        self.assertIsNotNone(restored)
        self.assertTrue(restored.dashed)
        self.assertIn(restored, self.e1.connections_out)
        self.assertIn(restored, self.e2.connections_in)

    async def test_snoop_undo_redo_syncs_source_connection_info(self):
        conn = await self._make_connection()
        self.e1.sync_requests = 0

        await conn.dispatch_setter("snoop", True)
        await Store.drain_tasks()

        self.assertTrue(conn.snoop)
        self.assertGreater(self.e1.sync_requests, 0)
        info = self.e1.synced_params()["connection_info"][0]
        self.assertTrue(info["snoop"])
        self.assertEqual(self.hist.next_undo_label(), "Set Snoop")

        self.e1.sync_requests = 0
        await self._undo()
        self.assertFalse(conn.snoop)
        self.assertGreater(self.e1.sync_requests, 0)
        info = self.e1.synced_params()["connection_info"][0]
        self.assertFalse(info["snoop"])

        self.e1.sync_requests = 0
        await self._redo()
        self.assertTrue(conn.snoop)
        self.assertGreater(self.e1.sync_requests, 0)
        info = self.e1.synced_params()["connection_info"][0]
        self.assertTrue(info["snoop"])

    async def test_port_change_undo_redo_reconnects_and_syncs_source(self):
        conn = await self._make_connection()
        self.fake_mfp.calls.clear()
        self.e1.sync_requests = 0

        async with self.hist.atom("Change port"):
            await conn.dispatch_setter("port_2", 1)
        await Store.drain_tasks()

        self.assertEqual(conn.port_2, 1)
        self.assertGreater(self.e1.sync_requests, 0)

        self.fake_mfp.calls.clear()
        self.e1.sync_requests = 0
        await self._undo()
        self.assertEqual(conn.port_2, 0)
        self.assertEqual(
            self.fake_mfp.calls,
            [("disconnect", 10, 0, 11, 1), ("connect", 10, 0, 11, 0)],
        )
        self.assertGreater(self.e1.sync_requests, 0)
        info = self.e1.synced_params()["connection_info"][0]
        self.assertEqual(info["port_2"], 0)

        self.fake_mfp.calls.clear()
        self.e1.sync_requests = 0
        await self._redo()
        self.assertEqual(conn.port_2, 1)
        self.assertEqual(
            self.fake_mfp.calls,
            [("disconnect", 10, 0, 11, 0), ("connect", 10, 0, 11, 1)],
        )
        self.assertGreater(self.e1.sync_requests, 0)
        info = self.e1.synced_params()["connection_info"][0]
        self.assertEqual(info["port_2"], 1)

    async def test_endpoint_change_undo_redo_updates_lists_and_sources(self):
        e3 = FakeEndpoint("to2", obj_id=12, id="e3")
        await e3.store_initialized()
        e3.undo_scope = self.scope

        conn = await self._make_connection()
        self.fake_mfp.calls.clear()
        self.e1.sync_requests = 0
        self.e2.sync_requests = 0
        e3.sync_requests = 0

        async with self.hist.atom("Change destination"):
            self.e2.connections_in.remove(conn)
            e3.connections_in.append(conn)
            await conn.dispatch_setter("obj_2", e3)
        await Store.drain_tasks()

        self.assertIs(conn.obj_2, e3)
        self.assertNotIn(conn, self.e2.connections_in)
        self.assertIn(conn, e3.connections_in)
        self.assertGreater(self.e1.sync_requests, 0)

        self.fake_mfp.calls.clear()
        self.e1.sync_requests = 0
        await self._undo()
        self.assertIs(conn.obj_2, self.e2)
        self.assertIn(conn, self.e2.connections_in)
        self.assertNotIn(conn, e3.connections_in)
        self.assertEqual(
            self.fake_mfp.calls,
            [("disconnect", 10, 0, 12, 0), ("connect", 10, 0, 11, 0)],
        )
        self.assertGreater(self.e1.sync_requests, 0)
        info = self.e1.synced_params()["connection_info"][0]
        self.assertIs(info["obj_2"], self.e2)

        self.fake_mfp.calls.clear()
        self.e1.sync_requests = 0
        await self._redo()
        self.assertIs(conn.obj_2, e3)
        self.assertNotIn(conn, self.e2.connections_in)
        self.assertIn(conn, e3.connections_in)
        self.assertEqual(
            self.fake_mfp.calls,
            [("disconnect", 10, 0, 11, 0), ("connect", 10, 0, 12, 0)],
        )
        self.assertGreater(self.e1.sync_requests, 0)
        info = self.e1.synced_params()["connection_info"][0]
        self.assertIs(info["obj_2"], e3)

    async def test_multi_object_delete_undo_restores_endpoints_and_connection(self):
        class DeletableEndpoint(FakeEndpoint):
            store_type = "ConnectionRestoreDeletableEndpoint"
            store_attrs = ["name", "obj_id"]

            def __init__(self, name="", obj_id=None, **kwargs):
                self.obj_id = obj_id
                super().__init__(name=name, obj_id=obj_id, **kwargs)

        restored_endpoints = []

        def endpoint_factory(**kwargs):
            ep = DeletableEndpoint(
                name=kwargs.get("name", ""),
                obj_id=kwargs.get("obj_id"),
                id=kwargs.get("id"),
                undoable=False,
            )
            restored_endpoints.append(ep)
            return ep

        self.manager.monitor(DeletableEndpoint, factory=endpoint_factory)
        e1 = DeletableEndpoint("from", obj_id=10, id="d1")
        e2 = DeletableEndpoint("to", obj_id=11, id="d2")
        await e1.store_initialized()
        await e2.store_initialized()
        e1.undo_scope = self.scope
        e2.undo_scope = self.scope
        self.e1 = e1
        self.e2 = e2
        await Store.drain_tasks()
        self.hist.reset()

        conn = await self._make_connection()
        self.hist.reset()
        self.fake_mfp.calls.clear()
        e1.sync_requests = 0

        async with self.hist.atom("Delete selection"):
            await conn.delete()
            await e1.delete()
            await e2.delete()
            await conn.delete()  # connection may also still be in selection list
        await Store.drain_tasks()

        self.assertEqual(self.hist.next_undo_label(), "Delete selection")
        self.assertIsNone(Store.find_store(conn.store_id()))
        self.assertIsNone(Store.find_store(e1.store_id()))
        self.assertIsNone(Store.find_store(e2.store_id()))

        await self._undo()
        restored_conn = Store.find_store(conn.store_id())
        restored_e1 = Store.find_store(e1.store_id())
        restored_e2 = Store.find_store(e2.store_id())
        self.assertIsNotNone(restored_conn)
        self.assertIsNotNone(restored_e1)
        self.assertIsNotNone(restored_e2)
        self.assertIs(restored_conn.obj_1, restored_e1)
        self.assertIs(restored_conn.obj_2, restored_e2)
        self.assertIn(restored_conn, restored_e1.connections_out)
        self.assertIn(restored_conn, restored_e2.connections_in)
        self.assertIn(restored_conn, self.appwin.registered)
        self.assertIn(("connect", 10, 0, 11, 0), self.fake_mfp.calls)
        self.assertGreater(e1.sync_requests, 0)

    async def test_accept_connection_undo_redo_keeps_connection_and_mode(self):
        conn = await self._make_connection(dashed=True)
        self.appwin.register(conn)
        self.fake_mfp.calls.clear()
        self.fake_mfp.kwargs_calls.clear()

        async with self.hist.atom("Accept connection"):
            await conn.dispatch_setter("dashed", False)
        await Store.drain_tasks()

        self.assertFalse(conn.dashed)
        self.assertEqual(self.hist.next_undo_label(), "Accept connection")

        await self._undo()
        self.assertTrue(conn.dashed)
        self.assertIs(Store.find_store(conn.store_id()), conn)
        self.assertIn(conn, self.e1.connections_out)
        self.assertIn(conn, self.e2.connections_in)
        self.assertIn(conn, self.appwin.registered)
        self.assertEqual(self.fake_mfp.calls, [("disconnect", 10, 0, 11, 0)])
        self.assertEqual(
            self.fake_mfp.kwargs_calls, [("disconnect", {"show_gui": False})]
        )
        pending = [
            mode
            for mode in self.appwin.input_mgr.minor_modes
            if getattr(mode, "connection", None) is conn
        ]
        self.assertEqual(len(pending), 1)

        self.fake_mfp.calls.clear()
        self.fake_mfp.kwargs_calls.clear()
        await self._redo()
        self.assertFalse(conn.dashed)
        self.assertIs(Store.find_store(conn.store_id()), conn)
        self.assertIn(conn, self.e1.connections_out)
        self.assertIn(conn, self.e2.connections_in)
        self.assertIn(conn, self.appwin.registered)
        self.assertEqual(self.fake_mfp.calls, [("connect", 10, 0, 11, 0)])
        self.assertEqual(
            self.fake_mfp.kwargs_calls, [("connect", {"show_gui": False})]
        )
        pending = [
            mode
            for mode in self.appwin.input_mgr.minor_modes
            if getattr(mode, "connection", None) is conn
        ]
        self.assertEqual(pending, [])
