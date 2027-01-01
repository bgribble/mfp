import asyncio
import itertools
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

import numpy as np
from flopsy import Store
from imgui_bundle import implot

from mfp import log
from mfp.gui.imgui.buffer_editor import BufferEditor
from mfp.gui.undo_history import UndoableStore, UndoHistory, UndoManager

_editor_counter = itertools.count()


class FakeBufferWindow:
    def __init__(self, manager):
        self.undo_manager = manager
        self.hud_messages = []

    def hud_write(self, message, **kwargs):
        self.hud_messages.append(message)


class BufferEditorUndoTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        log.log_quiet = True
        Store.setup_asyncio()

        self.editor_class = type(
            f"TestBufferEditor{next(_editor_counter)}",
            (BufferEditor,),
            {"store_type": f"TestBufferEditor{next(_editor_counter)}"},
        )
        self.window = FakeBufferWindow(None)
        self.manager = UndoManager(
            hud_callback=self.window.hud_write,
            active_scope_provider=lambda: None,
        )
        self.window.undo_manager = self.manager
        self.manager.monitor(self.editor_class)
        self.editor = self.editor_class(self.window)
        await self.editor.store_initialized()
        self.hist = self.manager.history_for(self.editor)
        self.hist.reset()

    async def asyncTearDown(self):
        self.editor.cancel_pending_selection_commit()
        await Store.drain_tasks()
        self.manager.drop_scope(self.editor)
        await self.editor.delete(undoable=False)
        await Store.drain_tasks()
        if self.editor_class in UndoableStore.undoable_store_types:
            UndoableStore.undoable_store_types.remove(self.editor_class)

    async def _undo(self):
        await self.hist.dispatch_action(UndoHistory.UNDO)
        await Store.drain_tasks()

    async def _redo(self):
        await self.hist.dispatch_action(UndoHistory.REDO)
        await Store.drain_tasks()

    async def test_playhead_move_is_undoable_with_label(self):
        await self.editor.playhead_move(2.5)
        await Store.drain_tasks()

        self.assertEqual(self.editor.playhead, 2.5)
        self.assertEqual(self.hist.next_undo_label(), "Move Playhead")
        self.assertIsNone(self.hist.next_redo_label())

        await self._undo()
        self.assertEqual(self.editor.playhead, 0)
        self.assertEqual(self.hist.next_redo_label(), "Move Playhead")
        self.assertIn("Undo: Move Playhead", self.window.hud_messages)

        await self._redo()
        self.assertEqual(self.editor.playhead, 2.5)
        self.assertIn("Redo: Move Playhead", self.window.hud_messages)

    async def test_selection_set_and_clear_are_undoable(self):
        await self.editor.playhead_set_selection(1.0, 2.0)
        await Store.drain_tasks()

        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 2.0)
        self.assertEqual(self.hist.next_undo_label(), "Set Selection")

        await self._undo()
        self.assertIsNone(self.editor.selection_start)
        self.assertIsNone(self.editor.selection_end)
        self.assertIsNone(self.editor.implot_selection)

        await self._redo()
        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 2.0)
        self.assertIsNotNone(self.editor.implot_selection)

        await self.editor.playhead_clear_selection()
        await Store.drain_tasks()
        self.assertIsNone(self.editor.selection_start)
        self.assertIsNone(self.editor.selection_end)
        self.assertEqual(self.hist.next_undo_label(), "Set Selection")

        await self._undo()
        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 2.0)

    async def test_selection_drag_commit_records_clean_diff(self):
        await self.editor.set_selection_bounds(1.0, 2.0, undoable=False)

        self.editor.queue_selection_preview(3.0, 4.0)
        await asyncio.sleep(0)
        await self.editor.flush_selection_preview()
        await self.editor.commit_pending_selection()
        await Store.drain_tasks()

        self.assertEqual(self.hist.next_undo_label(), "Set Selection")
        await self._undo()
        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 2.0)

        await self._redo()
        self.assertEqual(self.editor.selection_start, 3.0)
        self.assertEqual(self.editor.selection_end, 4.0)

    async def test_mouse_selection_preview_is_undoable(self):
        self.editor.SELECTION_COMMIT_DELAY = 0.01

        self.editor.queue_selection_preview(1.0, 2.0)
        await asyncio.sleep(0.03)
        await Store.drain_tasks()

        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 2.0)
        self.assertEqual(self.hist.next_undo_label(), "Set Selection")

        await self._undo()
        self.assertIsNone(self.editor.selection_start)
        self.assertIsNone(self.editor.selection_end)

        await self._redo()
        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 2.0)

    async def test_moving_selection_coalesces_into_one_undo_step(self):
        self.editor.SELECTION_COMMIT_DELAY = 0.02
        await self.editor.set_selection_bounds(1.0, 2.0)
        await Store.drain_tasks()

        self.editor.queue_selection_preview(2.0, 3.0)
        await asyncio.sleep(0.005)
        self.editor.queue_selection_preview(2.5, 3.5)
        await asyncio.sleep(0.05)
        await Store.drain_tasks()

        await self._undo()
        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 2.0)

        await self._redo()
        self.assertEqual(self.editor.selection_start, 2.5)
        self.assertEqual(self.editor.selection_end, 3.5)

    async def test_non_drag_selection_changes_request_implot_cancel(self):
        self.editor.channel_selections = [None]
        self.editor.channel_selections_active = [True]

        await self.editor.playhead_set_selection(1.0, 2.0)
        await Store.drain_tasks()
        self.assertTrue(self.editor._cancel_implot_selection)
        self.assertFalse(any(self.editor.channel_selections_active))

        await self._undo()
        self.assertIsNone(self.editor.selection_start)
        self.assertIsNone(self.editor.selection_end)
        self.assertTrue(self.editor._cancel_implot_selection)
        self.assertFalse(any(self.editor.channel_selections_active))

        self.editor._cancel_implot_selection = False
        self.editor.queue_selection_preview(1.0, 2.0)
        await asyncio.sleep(0)
        await Store.drain_tasks()
        self.assertFalse(self.editor._cancel_implot_selection)

    async def test_channel_option_updates_use_immutable_snapshots(self):
        self.editor.channel_options = [{"fx": True}]
        before = self.editor.channel_options

        await self.editor.set_channel_option(0, "mute", True)
        await Store.drain_tasks()

        self.assertEqual(self.editor.channel_options, [{"fx": True, "mute": True}])
        self.assertEqual(before, [{"fx": True}])
        self.assertIsNot(self.editor.channel_options, before)
        self.assertEqual(self.hist.next_undo_label(), "Set Channel Mute")

        await self._undo()
        self.assertEqual(self.editor.channel_options, [{"fx": True}])
        self.assertEqual(self.hist.next_redo_label(), "Set Channel Mute")

        await self.editor.set_channel_option(0, "fx", True)
        await Store.drain_tasks()
        self.assertEqual(self.hist.next_redo_label(), "Set Channel Mute")

        await self._redo()
        self.assertEqual(self.editor.channel_options, [{"fx": True, "mute": True}])

        await self.editor.set_channel_option(0, "spectrogram", None)
        await Store.drain_tasks()
        self.assertEqual(self.editor.channel_options, [{"fx": True, "mute": True}])
        self.assertEqual(self.hist.next_undo_label(), "Set Channel Mute")

    async def test_bpm_scales_selection_and_playhead_atomically(self):
        self.editor.buffer_units = self.editor.BEATS
        self.editor.selection_start = 1.0
        self.editor.selection_end = 2.0
        self.editor.playhead = 0.5

        await self.editor.set_buffer_bpm(120)
        await Store.drain_tasks()

        self.assertEqual(self.editor.buffer_bpm, 120)
        self.assertEqual(self.editor.selection_start, 2.0)
        self.assertEqual(self.editor.selection_end, 4.0)
        self.assertEqual(self.editor.playhead, 1.0)
        self.assertEqual(self.hist.next_undo_label(), "Set BPM")

        await self._undo()
        self.assertEqual(self.editor.buffer_bpm, 60)
        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 2.0)
        self.assertEqual(self.editor.playhead, 0.5)

        await self._redo()
        self.assertEqual(self.editor.buffer_bpm, 120)
        self.assertEqual(self.editor.selection_start, 2.0)
        self.assertEqual(self.editor.selection_end, 4.0)
        self.assertEqual(self.editor.playhead, 1.0)

    async def test_origin_update_undoes_selection_and_playhead(self):
        self.editor.selection_start = 2.0
        self.editor.selection_end = 4.0
        self.editor.playhead = 1.0

        await self.editor.set_buffer_origin(1.0)
        await Store.drain_tasks()

        self.assertEqual(self.editor.buffer_origin, 1.0)
        self.assertEqual(self.editor.selection_start, 1.0)
        self.assertEqual(self.editor.selection_end, 3.0)
        self.assertEqual(self.editor.playhead, 0)
        self.assertEqual(self.hist.next_undo_label(), "Set Time Origin")

        await self._undo()
        self.assertEqual(self.editor.buffer_origin, 0)
        self.assertEqual(self.editor.selection_start, 2.0)
        self.assertEqual(self.editor.selection_end, 4.0)
        self.assertEqual(self.editor.playhead, 1.0)

    async def test_units_conversion_undoes_state_and_view_limits(self):
        self.editor.buffer_data = [np.zeros(44100 * 2, dtype=np.float32)]
        self.editor.buffer_info = SimpleNamespace(rate=44100, channels=1)
        self.editor.buffer_bpm = 120
        self.editor.selection_start = 0.5
        self.editor.selection_end = 1.0
        self.editor.playhead = 0.25
        self.editor.implot_limits = implot.Rect(
            x_min=0.0, x_max=0.5, y_min=-1, y_max=1
        )

        await self.editor.set_buffer_units(self.editor.BEATS)
        await Store.drain_tasks()

        self.assertEqual(self.editor.buffer_units, self.editor.BEATS)
        self.assertAlmostEqual(self.editor.selection_start, 1.0)
        self.assertAlmostEqual(self.editor.selection_end, 2.0)
        self.assertAlmostEqual(self.editor.playhead, 0.5)
        self.assertAlmostEqual(self.editor.implot_limits.x.max, 1.0)
        self.assertAlmostEqual(self.editor.implot_total_time, 4.0)
        self.assertEqual(self.hist.next_undo_label(), "Set Time Units")

        await self._undo()
        self.assertEqual(self.editor.buffer_units, self.editor.SECONDS)
        self.assertAlmostEqual(self.editor.selection_start, 0.5)
        self.assertAlmostEqual(self.editor.selection_end, 1.0)
        self.assertAlmostEqual(self.editor.playhead, 0.25)
        self.assertAlmostEqual(self.editor.implot_limits.x.max, 0.5)
        self.assertAlmostEqual(self.editor.implot_total_time, 2.0)

    async def test_noop_preserves_redo_branch(self):
        await self.editor.playhead_move(2.0)
        await Store.drain_tasks()
        await self._undo()
        self.assertEqual(self.hist.next_redo_label(), "Move Playhead")
        history_before = list(self.hist.history)
        position_before = self.hist.position

        await self.editor.playhead_move(0)
        await self.editor.set_channel_option(0, "mute", True)
        await Store.drain_tasks()

        self.assertEqual(self.hist.history, history_before)
        self.assertEqual(self.hist.position, position_before)
        self.assertEqual(self.hist.next_redo_label(), "Move Playhead")

        await self.editor.playhead_move(3.0)
        await Store.drain_tasks()
        self.assertIsNone(self.hist.next_redo_label())
        self.assertEqual(self.hist.next_undo_label(), "Move Playhead")

    async def test_interactions_dispatch_state_actions(self):
        actions = []
        orig_dispatch = self.editor.dispatch

        async def capture(action, previous=None):
            actions.append(action.type_name)
            return await orig_dispatch(action, previous=previous)

        self.editor.dispatch = capture

        self.editor.queue_selection_preview(3.0, 4.0)
        await asyncio.sleep(0)
        await Store.drain_tasks()
        self.assertIn(self.editor.SET_SELECTION, actions)

        self.editor.queue_playhead_display(1.5)
        await asyncio.sleep(0)
        await Store.drain_tasks()
        self.assertIn(self.editor.SET_PLAYHEAD, actions)
        self.assertEqual(self.editor.playhead, 1.5)
        self.assertEqual(self.hist.history, [])

    async def test_no_history_message(self):
        self.assertEqual(self.hist.position, 0)
        self.assertIsNone(self.hist.next_undo_label())
        self.assertIsNone(self.hist.next_redo_label())
