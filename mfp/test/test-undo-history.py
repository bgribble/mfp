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
        self.restored_stores = []

        def store_factory(**kwargs):
            store = self.store_cls(**kwargs)
            self.restored_stores.append(store)
            return store

        self.manager.monitor(self.store_cls, factory=store_factory)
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

    async def test_record_new_store_creation_undo_redo(self):
        new_store = self.store_cls(id="2", value=42)
        await new_store.store_initialized()
        new_store.undo_scope = self.scope
        await Store.drain_tasks()
        self.hist.reset()

        async with self.hist.atom("Paste"):
            self.assertTrue(await self.manager.record_new_store(new_store, scope=self.scope))
        await Store.drain_tasks()

        self.assertEqual(len(self.hist.history), 3)
        self.assertEqual(self.hist.next_undo_label(), "Paste")

        await self._undo()
        self.assertIsNone(Store.find_store(new_store.store_id()))

        history_after_undo = list(self.hist.history)
        await self.hist.dispatch_action(UndoHistory.REDO)
        await Store.drain_tasks()
        self.assertEqual(self.hist.history, history_after_undo)
        self.assertEqual(self.hist.position, 0)
        restored = Store.find_store("UndoHistoryTestStore:2")
        self.assertIsNotNone(restored)
        self.assertEqual(restored.value, 42)

    async def test_history_entry_limit_trims_oldest_actions(self):
        self.hist.max_history_entries = 3
        self.hist.max_history_transactions = None

        for value in (1, 2, 3, 4):
            await self._set(value)

        self.assertEqual(len(self.hist.history), 3)
        self.assertEqual(self.hist.position, 0)

        for _ in range(3):
            await self._undo()
        self.assertEqual(self.store.value, 1)
        self.assertEqual(self.hist.position, 3)

    async def test_history_transaction_limit_trims_whole_atoms(self):
        self.hist.max_history_entries = None
        self.hist.max_history_transactions = 2

        async with self.hist.atom("First"):
            await self._set(1)
        async with self.hist.atom("Second"):
            await self._set(2)
        async with self.hist.atom("Third"):
            await self._set(3)
        await Store.drain_tasks()

        self.assertEqual(len(self.hist.history), 6)
        self.assertFalse(
            any(item[1].payload.get("label") == "First" for item in self.hist.history)
        )
        self.assertEqual(self.hist.next_undo_label(), "Third")

        await self._undo()
        self.assertEqual(self.store.value, 2)
        self.assertEqual(self.hist.next_undo_label(), "Second")
        await self._undo()
        self.assertEqual(self.store.value, 1)
        self.assertEqual(self.hist.position, len(self.hist.history))

    async def test_single_oversized_atom_is_kept_intact(self):
        self.hist.max_history_entries = 4
        self.hist.max_history_transactions = None

        await self._set(9)
        async with self.hist.atom("Big"):
            await self._set(10)
            await self._set(11)
            await self._set(12)
        await Store.drain_tasks()

        self.assertGreater(len(self.hist.history), 4)
        self.assertEqual(self.hist.next_undo_label(), "Big")
        await self._undo()
        self.assertEqual(self.store.value, 9)
        self.assertEqual(self.hist.position, len(self.hist.history))

    async def test_multi_scope_independence(self):
        scope_b = TestScope()
        active = [self.scope]
        self.manager.set_active_scope_provider(lambda: active[0])
        store_b = self.store_cls(id="2", value=0)
        store_b.undo_scope = scope_b
        await store_b.store_initialized()
        hist_b = self.manager.history_for(scope_b)
        self.hist.reset()
        hist_b.reset()

        # actions route to the store's own scope regardless of active scope
        await self._set(1)
        await store_b.dispatch_setter("value", 7)
        await Store.drain_tasks()
        self.assertEqual(len(self.hist.history), 1)
        self.assertEqual(len(hist_b.history), 1)
        self.assertEqual(self.hist.next_undo_label(), "Set Value")
        self.assertEqual(hist_b.next_undo_label(), "Set Value")

        # switching the active scope switches undo target without mixing histories
        active[0] = scope_b
        self.assertIs(self.manager.active_history, hist_b)
        self.assertTrue(await self.manager.undo())
        await Store.drain_tasks()
        self.assertEqual(store_b.value, 0)
        self.assertEqual(self.store.value, 1)
        self.assertEqual(self.hist.position, 0)
        self.assertEqual(hist_b.position, 1)
        self.assertEqual(hist_b.next_redo_label(), "Set Value")

        active[0] = self.scope
        self.assertIs(self.manager.active_history, self.hist)
        self.assertTrue(await self.manager.undo())
        await Store.drain_tasks()
        self.assertEqual(self.store.value, 0)
        self.assertEqual(hist_b.position, 1)

        # a scoped atom does not affect another scope's history
        async with self.manager.atom("Scoped", scope=scope_b):
            pass
        self.assertEqual(self.hist.atoms_open, 0)

        # dropping one scope leaves other scopes' histories intact
        self.manager.drop_scope(scope_b)
        self.assertIsNot(self.manager.history_for(scope_b), hist_b)
        self.assertEqual(self.manager.history_for(scope_b).history, [])
        self.assertEqual(hist_b.history, [])
        self.assertEqual(self.hist.position, 1)
        self.assertEqual(self.hist.next_redo_label(), "Set Value")

    async def test_drop_active_scope_clears_active_target(self):
        scope_b = TestScope()
        self.manager.set_active_scope_provider(None)
        self.manager.active_scope = scope_b
        hist_b = self.manager.history_for(scope_b)
        self.assertIs(self.manager.active_history, hist_b)

        self.manager.drop_scope(scope_b)

        self.assertIsNone(self.manager.active_scope)
        self.assertIsNone(self.manager.active_history)
