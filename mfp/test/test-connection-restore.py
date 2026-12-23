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
        super().__init__(**kwargs)
        self.obj_id = obj_id
        self.connections_out = []
        self.connections_in = []
        self.dsp_outlets = [0]
        self.position_z = 0
        self.layer = None

    def get_position(self):
        return (0, 0)


class FakeMFP:
    def __init__(self):
        self.calls = []

    async def connect(self, *args):
        self.calls.append(("connect",) + args)

    async def disconnect(self, *args):
        self.calls.append(("disconnect",) + args)


class FakeInputMgr:
    def __init__(self):
        self.minor_modes = []


class FakeAppWin:
    def __init__(self):
        self.input_mgr = FakeInputMgr()
        self.registered = []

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
