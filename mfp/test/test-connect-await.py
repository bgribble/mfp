import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from mfp import Uninit, patch_json
from mfp.mfp_app import MFPApp
from mfp.mfp_command import MFPCommand
from mfp.processor import Processor


class FakeGuiCommand:
    def __init__(self):
        self.calls = []
        self.completed = False

    async def connect(self, *args):
        self.calls.append(args)
        await asyncio.sleep(0.01)
        self.completed = True

    async def disconnect(self, *args):
        self.calls.append(args)


class AwaitGuiConnectTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = MFPApp()
        self.old_gui_command = getattr(self.app, "gui_command", None)

    async def asyncTearDown(self):
        self.app.gui_command = self.old_gui_command

    def _make_processor(self, obj_id, name, inlets=0, outlets=0):
        proc = Processor.__new__(Processor)
        proc.obj_id = obj_id
        proc.name = name
        proc.init_type = name
        proc.init_args = None
        proc.inlets = [Uninit] * inlets
        proc.outlets = [Uninit] * outlets
        proc.connections_in = [[] for _ in range(inlets)]
        proc.connections_out = [[] for _ in range(outlets)]
        proc.dsp_inlets = []
        proc.dsp_outlets = []
        proc.gui_created = True
        proc.display_type = "processor"
        return proc

    async def test_processor_connect_awaits_gui_when_requested(self):
        gui = FakeGuiCommand()
        self.app.gui_command = gui
        src = self._make_processor(1, "src", outlets=1)
        dst = self._make_processor(2, "dst", inlets=1)

        self.assertTrue(await src.connect(0, dst, 0, await_gui=True))

        self.assertTrue(gui.completed)
        self.assertEqual(gui.calls, [(1, 0, 2, 0)])

    async def test_processor_connect_show_gui_false_skips_gui_command(self):
        gui = FakeGuiCommand()
        self.app.gui_command = gui
        src = self._make_processor(1, "src", outlets=1)
        dst = self._make_processor(2, "dst", inlets=1)

        self.assertTrue(await src.connect(0, dst, 0, show_gui=False))

        self.assertEqual(gui.calls, [])

    async def test_processor_disconnect_show_gui_false_skips_gui_command(self):
        gui = FakeGuiCommand()
        self.app.gui_command = gui
        src = self._make_processor(1, "src", outlets=1)
        dst = self._make_processor(2, "dst", inlets=1)
        await src.connect(0, dst, 0, show_gui=False)

        self.assertTrue(await src.disconnect(0, dst, 0, show_gui=False))

        self.assertEqual(gui.calls, [])

    async def test_mfp_command_show_gui_false_passthrough(self):
        gui = FakeGuiCommand()
        self.app.gui_command = gui
        src = self._make_processor(1, "src", outlets=1)
        dst = self._make_processor(2, "dst", inlets=1)
        old_objects = self.app.objects
        self.app.objects = {1: src, 2: dst}
        try:
            cmd = MFPCommand()
            await cmd.connect(1, 0, 2, 0, show_gui=False)
            await cmd.disconnect(1, 0, 2, 0, show_gui=False)
        finally:
            self.app.objects = old_objects

        self.assertEqual(gui.calls, [])

    async def test_json_unpack_connections_passes_await_gui(self):
        calls = []

        class FakeSource:
            async def connect(self, outlet, target, inlet, await_gui=False):
                calls.append((outlet, target, inlet, await_gui))

        class FakePatch:
            pass

        target = object()
        data = {"objects": {"1": {"connections": [[[2, 0]]]}}}
        idmap = {1: FakeSource(), 2: target}

        await patch_json.json_unpack_connections(
            FakePatch(), data, idmap, await_gui=True
        )

        self.assertEqual(calls, [(0, target, 0, True)])

    async def test_rename_obj_missing_object_is_noop(self):
        MFPCommand().rename_obj(999999, "missing")

    async def test_clipboard_paste_awaits_gui_connections(self):
        class FakePatch:
            async def json_unpack_objects(self, jdata, scope):
                return {1: SimpleNamespace(obj_id=7)}

            async def json_unpack_connections(self, jdata, idmap, await_gui=False):
                self.await_gui = await_gui

        patch = FakePatch()
        result = await self.app.clipboard_paste("{}", patch, None, None)

        self.assertEqual(result, [7])
        self.assertTrue(patch.await_gui)
