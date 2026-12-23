from unittest import IsolatedAsyncioTestCase

from flopsy.store import Store

from mfp import log
from mfp.gui.undo_history import UndoableStore, UndoHistory, UndoManager, UndoScope


def _test_store_init(self, value=0, **kwargs):
    self.value = value
    UndoableStore.__init__(self, **kwargs)


class TestScope(UndoScope):
    pass


class UndoHistoryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        log.log_quiet = True
        Store.setup_asyncio()
        self.scope = TestScope()
        self.manager = UndoManager(active_scope_provider=lambda: self.scope)
        self.store_cls = type(
            "UndoHistoryTestStore",
            (UndoableStore,),
            {
                "store_type": "UndoHistoryTestStore",
                "store_attrs": ["value"],
                "__init__": _test_store_init,
            },
        )
        self.manager.monitor(self.store_cls)
        self.store = self.store_cls(id="1", value=0)
        await self.store.store_initialized()
        self.store.undo_scope = self.scope
        self.hist = self.manager.history_for(self.scope)
        self.hist.reset()

    async def asyncTearDown(self):
        await Store.drain_tasks()
        self.manager.drop_scope(self.scope)
        if self.store_cls in UndoableStore.undoable_store_types:
            UndoableStore.undoable_store_types.remove(self.store_cls)

    async def _set(self, value):
        await self.store.dispatch_setter("value", value)
        await Store.drain_tasks()

    async def _undo(self):
        await self.hist.dispatch_action(UndoHistory.UNDO)
        await Store.drain_tasks()

    async def test_noop_action_at_position_zero_not_recorded(self):
        await self._set(0)

        self.assertEqual(self.hist.history, [])
        self.assertEqual(self.hist.position, 0)
        self.assertIsNone(self.hist.next_undo_label())

    async def test_noop_action_preserves_redo_branch(self):
        await self._set(1)
        await self._undo()
        self.assertEqual(self.hist.position, 1)
        self.assertEqual(self.hist.next_redo_label(), "Set Value")

        await self._set(0)  # same value: empty state_diff

        self.assertEqual(len(self.hist.history), 1)
        self.assertEqual(self.hist.position, 1)
        self.assertEqual(self.hist.next_redo_label(), "Set Value")

    async def test_empty_atom_preserves_redo_branch(self):
        await self._set(1)
        await self._undo()
        history_before = list(self.hist.history)
        position_before = self.hist.position

        async with self.hist.atom("No-op atom"):
            await self._set(0)

        await Store.drain_tasks()
        self.assertEqual(self.hist.history, history_before)
        self.assertEqual(self.hist.position, position_before)
        self.assertEqual(self.hist.next_redo_label(), "Set Value")
        self.assertEqual(self.hist._pending_atoms, [])

    async def test_failing_atom_preserves_redo_branch(self):
        await self._set(1)
        await self._undo()
        history_before = list(self.hist.history)
        position_before = self.hist.position

        with self.assertRaises(RuntimeError):
            async with self.hist.atom("Failing atom"):
                raise RuntimeError("boom")

        await Store.drain_tasks()
        self.assertEqual(self.hist.history, history_before)
        self.assertEqual(self.hist.position, position_before)
        self.assertEqual(self.hist.atoms_open, 0)
        self.assertEqual(self.hist._pending_atoms, [])

    async def test_meaningful_atom_truncates_redo_branch(self):
        await self._set(1)
        await self._undo()
        self.assertEqual(self.hist.position, 1)

        async with self.hist.atom("Change value"):
            await self._set(2)
        await Store.drain_tasks()

        self.assertEqual(self.store.value, 2)
        self.assertEqual(self.hist.position, 0)
        self.assertEqual(len(self.hist.history), 3)
        self.assertEqual(self.hist.next_undo_label(), "Change value")
        self.assertIsNone(self.hist.next_redo_label())

        await self._undo()
        self.assertEqual(self.store.value, 0)
        self.assertEqual(self.hist.position, 3)
        self.assertEqual(self.hist.next_redo_label(), "Change value")

    async def test_mixed_atom_records_only_meaningful_actions(self):
        await self._set(5)
        await self._undo()

        async with self.hist.atom("Mixed atom"):
            await self._set(0)  # no-op
            await self._set(3)  # meaningful
        await Store.drain_tasks()

        self.assertEqual(self.store.value, 3)
        self.assertEqual(self.hist.position, 0)
        self.assertEqual(len(self.hist.history), 3)
        self.assertEqual(self.hist.next_undo_label(), "Mixed atom")

    async def test_nested_empty_atom_inside_outer_content(self):
        async with self.hist.atom("Outer"):
            await self._set(4)
            async with self.hist.atom("Inner empty"):
                await self._set(4)
        await Store.drain_tasks()

        self.assertEqual(len(self.hist.history), 3)
        self.assertFalse(
            any(item[1].payload.get("label") == "Inner empty" for item in self.hist.history)
        )

    async def test_nested_meaningful_atom_inside_empty_outer(self):
        async with self.hist.atom("Outer empty"):
            async with self.hist.atom("Inner meaningful"):
                await self._set(7)
        await Store.drain_tasks()

        self.assertEqual(self.store.value, 7)
        self.assertEqual(len(self.hist.history), 5)
        self.assertEqual(self.hist.next_undo_label(), "Outer empty")

    async def test_store_delete_recorded_without_dispatch_diff(self):
        await self.store.delete()
        await Store.drain_tasks()

        self.assertTrue(
            any(item[1].type_name == Store.STORE_DELETE for item in self.hist.history)
        )
