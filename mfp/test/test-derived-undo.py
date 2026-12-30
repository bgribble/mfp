from unittest import IsolatedAsyncioTestCase

from flopsy.store import Store

import mfp.gui.base_element as base_element_module
import mfp.gui.modes.patch_edit  # noqa: F401 - break import cycle
from mfp.gui.base_element import BaseElement
from mfp.gui.enum_element import EnumElement
from mfp.gui.imgui.app_window import info_panel
from mfp.gui.processor_element import ProcessorElement
from mfp.gui.text_widget import TextWidget
from mfp.gui.undo_history import UndoManager, UndoScope
from mfp.gui_main import MFPGUI

_MISSING = object()


class FakeColor:
    pass


class FakeColorDB:
    def find(self, *args, **kwargs):
        return FakeColor()


class FakeLabel:
    def __init__(self, *args, **kwargs):
        self.text = ""
        self.properties = {"width": 20, "height": 10}

    def signal_listen(self, *args, **kwargs):
        return 1

    def set_text(self, text):
        self.text = text

    def get_text(self):
        return self.text

    def set_markup(self, text):
        self.text = text

    def get_property(self, prop):
        return self.properties.get(prop, 0)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class TestScope(UndoScope):
    pass


class FakeMFP:
    async def send(self, *args, **kwargs):
        pass


class FakeWindow:
    def __init__(self, manager, scope):
        self.undo_manager = manager
        self.selected_patch = scope


class DerivedUndoTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        Store.setup_asyncio()
        self.old_color_db = base_element_module.ColorDB
        self.old_text_backend = TextWidget.get_backend
        base_element_module.ColorDB = FakeColorDB
        TextWidget.get_backend = classmethod(lambda cls, backend_name: FakeLabel)

        self.gui = MFPGUI()
        self.saved_gui = {}
        for attr in (
            "objects",
            "style_defaults",
            "style_vars",
            "backend_name",
            "mfp",
            "appwin",
        ):
            self.saved_gui[attr] = getattr(self.gui, attr, _MISSING)
        self.gui.objects = {}
        self.gui.style_defaults = {}
        self.gui.style_vars = {}
        self.gui.backend_name = "imgui"
        self.gui.mfp = FakeMFP()

        self.scope = TestScope()
        self.manager = UndoManager(active_scope_provider=lambda: self.scope)
        self.hist = self.manager.history_for(self.scope)
        self.window = FakeWindow(self.manager, self.scope)
        self.gui.appwin = self.window

        manager = self.manager

        class TestProcessor(ProcessorElement):
            store_type = "DerivedUndoTestProcessor"

            def __init__(self, window, x, y, **kwargs):
                super().__init__(window, x, y, **kwargs)

            def label_changed_cb(self, *args):
                pass

        class TestChild(BaseElement):
            store_type = "DerivedUndoTestChild"
            display_type = "testchild"

        class TestEnum(EnumElement):
            store_type = "DerivedUndoTestEnum"

            def __init__(self, window, x, y, **kwargs):
                super().__init__(window, x, y, **kwargs)

            def request_sync(self, deferred=False):
                pass

            def redraw(self):
                pass

        self.TestProcessor = TestProcessor
        self.TestChild = TestChild
        self.TestEnum = TestEnum
        for store_type in (TestProcessor, TestChild, TestEnum):
            manager.monitor(store_type)

    async def asyncTearDown(self):
        await Store.drain_tasks()
        self.manager.drop_scope(self.scope)
        base_element_module.ColorDB = self.old_color_db
        TextWidget.get_backend = self.old_text_backend
        for attr, value in self.saved_gui.items():
            if value is _MISSING:
                if hasattr(self.gui, attr):
                    delattr(self.gui, attr)
            else:
                setattr(self.gui, attr, value)

    async def _undo(self):
        await self.manager.undo(scope=self.scope)
        await Store.drain_tasks()

    async def _redo(self):
        await self.manager.redo(scope=self.scope)
        await Store.drain_tasks()

    async def test_info_panel_enum_clamp_is_one_atomic_undo_step(self):
        enum = self.TestEnum(self.window, 10, 10, id="enum-1")
        await enum.store_initialized()
        enum.obj_id = 42
        enum.value = 50.0
        enum.min_value = 0.0
        enum.max_value = 100.0
        enum._undo_scope = self.scope
        await Store.drain_tasks()
        self.hist.reset()

        await info_panel.apply_setter(self.window, enum, "min_value", 60.0)
        await Store.drain_tasks()

        self.assertEqual(enum.min_value, 60.0)
        self.assertEqual(enum.value, 60.0)
        self.assertEqual(self.hist.next_undo_label(), "Set Min value")
        history_len = len(self.hist.history)

        await self._undo()
        self.assertEqual(enum.min_value, 0.0)
        self.assertEqual(enum.value, 50.0)
        self.assertEqual(len(self.hist.history), history_len)

        await self._redo()
        self.assertEqual(enum.min_value, 60.0)
        self.assertEqual(enum.value, 60.0)
        self.assertEqual(len(self.hist.history), history_len)

    async def test_show_label_child_moves_are_one_atomic_undo_step(self):
        proc = self.TestProcessor(self.window, 10, 10, id="proc-1")
        await proc.store_initialized()
        proc._undo_scope = self.scope
        child = self.TestChild(self.window, 20, 120, id="child-1")
        await child.store_initialized()
        child._undo_scope = self.scope
        child.position_y = 120
        child.export_offset_y = 0
        proc.children.add(child)
        await Store.drain_tasks()
        self.hist.reset()

        await info_panel.apply_setter(self.window, proc, "show_label", False)
        await Store.drain_tasks()

        self.assertFalse(proc.show_label)
        self.assertEqual(child.position_y, 102)
        self.assertEqual(child.export_offset_y, -18)
        self.assertEqual(self.hist.next_undo_label(), "Set Show label")
        history_len = len(self.hist.history)

        await self._undo()
        self.assertTrue(proc.show_label)
        self.assertEqual(child.position_y, 120)
        self.assertEqual(child.export_offset_y, 0)
        self.assertEqual(len(self.hist.history), history_len)

        await self._redo()
        self.assertFalse(proc.show_label)
        self.assertEqual(child.position_y, 102)
        self.assertEqual(child.export_offset_y, -18)
        self.assertEqual(len(self.hist.history), history_len)
