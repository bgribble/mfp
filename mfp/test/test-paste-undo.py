from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from flopsy.store import Store

import mfp.gui.base_element as base_element_module
import mfp.gui.modes.patch_edit  # noqa: F401 - break import cycle
from mfp.gui.app_window import AppWindow
from mfp.gui.undo_history import UndoableStore, UndoHistory, UndoManager, UndoScope
from mfp.gui_main import MFPGUI
from mfp.mfp_app import MFPApp

_MISSING = object()


class FakeColor:
    pass


class FakeColorDB:
    def find(self, *args, **kwargs):
        return FakeColor()


class TestScope(UndoScope):
    pass


class FakeElement(UndoableStore):
    store_type = "PasteTestElement"
    store_attrs = ["name", "layer"]

    def __init__(self, name="", **kwargs):
        self.name = name
        self.layer = None
        self.obj_id = None
        self.connections_out = []
        self.connections_in = []
        self.store_undoable = kwargs.pop("store_undoable", True)
        super().__init__(**kwargs)

    async def dispatch_setter(self, param_name, newvalue):
        setattr(self, param_name, newvalue)


class FakeConnection(UndoableStore):
    store_type = "PasteTestConnection"
    store_attrs = ["obj_1", "obj_2", "port_1", "port_2", "dashed"]

    def __init__(
        self,
        obj_1=None,
        obj_2=None,
        port_1=0,
        port_2=0,
        dashed=False,
        **kwargs,
    ):
        self.obj_1 = obj_1
        self.obj_2 = obj_2
        self.port_1 = port_1
        self.port_2 = port_2
        self.dashed = dashed
        super().__init__(**kwargs)


class FakeMFP:
    def __init__(self, window):
        self.window = window
        self.calls = []
        self.next_id = 100
        self.fail_paste = False
        self.elements = []

    async def clipboard_paste(
        self, json_txt, patch_id, scope_name, mode, layer_name=None
    ):
        self.calls.append((json_txt, patch_id, scope_name, mode, layer_name))
        if self.fail_paste:
            return None

        e1 = FakeElement("first", id=f"e{self.next_id}")
        e1.obj_id = self.next_id
        self.next_id += 1
        e2 = FakeElement("second", id=f"e{self.next_id}")
        e2.obj_id = self.next_id
        self.next_id += 1

        conn = FakeConnection(
            obj_1=e1,
            obj_2=e2,
            port_1=0,
            port_2=0,
            dashed=False,
            id=f"c{self.next_id}",
        )
        e1.connections_out.append(conn)
        e2.connections_in.append(conn)

        for elem in (e1, e2):
            MFPGUI().objects[elem.obj_id] = elem
            self.elements.append(elem)
        return [e1.obj_id, e2.obj_id]


class FakePasteWindow:
    def __init__(self, manager, patch, layer):
        self.undo_manager = manager
        self.selected_patch = patch
        self.selected_layer = layer
        self.selected = []
        self.clipboard = '{"objects": {}}'

    def clipboard_get(self):
        return self.clipboard

    async def unselect_all(self):
        self.selected = []

    async def select(self, obj):
        if obj not in self.selected:
            self.selected.append(obj)


class PasteUndoTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        Store.setup_asyncio()
        self.old_color_db = base_element_module.ColorDB
        base_element_module.ColorDB = FakeColorDB

        self.gui = MFPGUI()
        self.saved_gui = {}
        for attr in ("objects", "style_defaults", "style_vars", "backend_name", "mfp", "appwin"):
            self.saved_gui[attr] = getattr(self.gui, attr, _MISSING)
        self.gui.objects = {}
        self.gui.style_defaults = {}
        self.gui.style_vars = {}
        self.gui.backend_name = "imgui"

        self.patch = TestScope()
        self.patch.obj_id = 55
        self.layer = SimpleNamespace(name="Layer 1", scope="__patch__")
        self.manager = UndoManager(active_scope_provider=lambda: self.patch)
        self.hist = self.manager.history_for(self.patch)
        self.hist.reset()
        self.window = FakePasteWindow(self.manager, self.patch, self.layer)
        self.fake_mfp = FakeMFP(self.window)
        self.gui.mfp = self.fake_mfp
        self.gui.appwin = self.window

    async def asyncTearDown(self):
        await Store.drain_tasks()
        self.manager.drop_scope(self.patch)
        base_element_module.ColorDB = self.old_color_db
        for attr, value in self.saved_gui.items():
            if value is _MISSING:
                if hasattr(self.gui, attr):
                    delattr(self.gui, attr)
            else:
                setattr(self.gui, attr, value)

    async def _paste(self, action_label="Paste"):
        return await AppWindow.clipboard_paste(
            self.window, action_label=action_label
        )

    async def test_paste_records_one_atomic_transaction(self):
        result = await self._paste()
        await Store.drain_tasks()

        self.assertTrue(result)
        # Two elements + one internal connection + atom markers.
        self.assertEqual(len(self.hist.history), 5)
        self.assertEqual(self.hist.position, 0)
        self.assertEqual(self.hist.next_undo_label(), "Paste")

        store_ids = [item[0] for item in self.hist.history]
        self.assertEqual(store_ids[0], self.hist.store_id())
        self.assertEqual(store_ids[-1], self.hist.store_id())
        self.assertTrue(store_ids[1].startswith("PasteTestConnection:"))
        self.assertTrue(store_ids[2].startswith("PasteTestElement:"))
        self.assertTrue(store_ids[3].startswith("PasteTestElement:"))
        self.assertEqual(self.fake_mfp.calls[0][4], "Layer 1")

        self.assertEqual(len(self.window.selected), 2)
        self.assertTrue(all(e.layer is self.layer for e in self.fake_mfp.elements))

    async def test_paste_action_label_can_be_duplicate(self):
        result = await self._paste(action_label="Duplicate")
        await Store.drain_tasks()

        self.assertTrue(result)
        self.assertEqual(self.hist.next_undo_label(), "Duplicate")

    async def test_failed_paste_preserves_redo_branch(self):
        await self._paste()
        await Store.drain_tasks()
        await self.hist.dispatch_action(UndoHistory.UNDO)
        await Store.drain_tasks()
        history_before = list(self.hist.history)
        position_before = self.hist.position

        self.fake_mfp.fail_paste = True
        result = await self._paste()
        await Store.drain_tasks()

        self.assertFalse(result)
        self.assertEqual(self.hist.history, history_before)
        self.assertEqual(self.hist.position, position_before)
        self.assertEqual(self.hist.next_redo_label(), "Paste")

    async def test_paste_skips_non_undoable_elements(self):
        original_clipboard_paste = self.fake_mfp.clipboard_paste

        async def non_undoable_paste(*args, **kwargs):
            ids = await original_clipboard_paste(*args, **kwargs)
            for obj in self.fake_mfp.elements:
                obj.store_undoable = False
            return ids

        self.fake_mfp.clipboard_paste = non_undoable_paste
        result = await self._paste()
        await Store.drain_tasks()

        self.assertTrue(result)
        self.assertEqual(self.hist.history, [])
        self.assertEqual(self.hist.position, 0)

    async def test_main_paste_overrides_target_layer(self):
        captured = []

        class FakePatch:
            async def json_unpack_objects(self, jdata, scope):
                captured.append(jdata)
                return {}

            async def json_unpack_connections(self, jdata, idmap, await_gui=False):
                pass

        app = MFPApp()
        old_gui_command = getattr(app, "gui_command", None)
        try:
            await app.clipboard_paste(
                '{"objects": {"1": {"gui_params": {"layername": "Old Layer"}}}}',
                FakePatch(),
                None,
                None,
                layer_name="New Layer",
            )
        finally:
            app.gui_command = old_gui_command

        gui_params = captured[0]["objects"]["1"]["gui_params"]
        self.assertEqual(gui_params["layername"], "New Layer")
