import asyncio
import logging
import weakref
from contextlib import aclosing, asynccontextmanager, contextmanager

from flopsy.reducer import reducer
from flopsy.saga import saga
from flopsy.store import Store

logger = logging.getLogger(__name__)

_MISSING = object()

_ACTION_TOKEN_LABELS = {
    "BPM": "BPM",
    "BUF": "Buffer",
    "DSP": "DSP",
    "ID": "ID",
    "LV2": "LV2",
    "MIDI": "MIDI",
    "OBJ": "Object",
    "OSC": "OSC",
}


def _default_action_label(action):
    action_type = action.type_name
    if action_type == Store.STORE_INIT:
        return "Create"
    if action_type == Store.STORE_DELETE:
        return "Delete"
    words = [
        _ACTION_TOKEN_LABELS.get(token, token.capitalize())
        for token in action_type.split("_")
    ]
    return " ".join(words)


class StoreTag:
    def __init__(self, store):
        self.store_id = store.store_id()


class UndoScope:
    """Mixin for objects that own an undo history (documents/editor contexts)."""

    undo_scope_id = None

    @property
    def undo_scope(self):
        return self

    def undo_scope_name(self):
        for attr in ("obj_name", "name", "title"):
            value = getattr(self, attr, None)
            if value:
                return str(value)
        return type(self).__name__


class UndoableStore(Store):
    # implementations must define store_type
    store_type = None
    undo_scope = None

    undoable_store_types = []

    def __init_subclass__(cls):
        super().__init_subclass__()
        cls.install_reducer(UndoableStore.RESTORE_STATE, cls.store_attrs)
        UndoableStore.undoable_store_types.append(cls)

    @reducer
    def restore_state(self, action, state, previous):
        # INIT and DELETE will be handled in the saga
        if action.type_name in (Store.STORE_INIT, Store.STORE_DELETE):
            return previous

        trigger_type = action.payload.get("trigger").type_name
        diff = action.payload.get("state_diff")
        if state in diff:
            next_state = diff.get(state)[0 if trigger_type == "UNDO" else 1]
            if isinstance(next_state, StoreTag):
                next_state = Store.find_store(next_state.store_id)
            return next_state
        return previous


class UndoHistory(UndoableStore):
    store_attrs = ["position", "history", "atoms_open"]

    # actions without reducers
    ERROR = "ERROR"
    UNDO = "UNDO"
    REDO = "REDO"

    default_max_history_entries = 1000
    default_max_history_transactions = 200

    def __init__(self, manager=None, scope=None):
        self.manager = manager
        self.max_history_entries = getattr(
            manager, "max_history_entries", self.default_max_history_entries
        )
        self.max_history_transactions = getattr(
            manager, "max_history_transactions", self.default_max_history_transactions
        )
        self._scope_ref = None
        self._scope_obj = None
        if scope is not None:
            try:
                self._scope_ref = weakref.ref(scope)
            except TypeError:
                self._scope_obj = scope

        self.position = 0
        self.history = []
        self.atoms_open = 0
        self._pending_atoms = []

        super().__init__()

    @property
    def scope(self):
        if self._scope_ref is not None:
            return self._scope_ref()
        return self._scope_obj

    @property
    def hud_callback(self):
        if self.manager is None:
            return None
        return getattr(self.manager, "hud_callback", None)

    def _hud_write(self, message):
        cb = self.hud_callback
        if cb is not None:
            cb(message)

    @asynccontextmanager
    async def atom(self, label=None):
        payload = {"label": label} if label is not None else {}
        await self.dispatch_action(self.ATOM_START, **payload)
        try:
            yield
        finally:
            await self.dispatch_action(self.ATOM_END)

    def reset(self):
        # Internal maintenance; do not dispatch an action (which could be recorded).
        self.history = []
        self.position = 0
        self.atoms_open = 0
        self._pending_atoms = []

    def _is_atom_marker_item(self, item):
        return self._is_atom_marker(item[0], item[1])

    def _find_transaction_start(self, end):
        """Return the start index of the oldest transaction ending at `end`."""
        idx = end - 1
        item = self.history[idx]
        if not self._is_atom_marker_item(item):
            return idx
        if item[1].type_name != self.ATOM_START:
            return idx
        depth = 0
        while idx >= 0:
            item = self.history[idx]
            if self._is_atom_marker_item(item):
                if item[1].type_name == self.ATOM_START:
                    depth += 1
                elif item[1].type_name == self.ATOM_END:
                    depth -= 1
                    if depth == 0:
                        return idx
            idx -= 1
        return 0

    def _trim_history(self):
        """Trim oldest complete transactions to respect history limits."""
        entries_limit = self.max_history_entries
        tx_limit = self.max_history_transactions
        entries_enabled = entries_limit is not None and entries_limit > 0
        tx_enabled = tx_limit is not None and tx_limit > 0
        if not self.history or not (entries_enabled or tx_enabled):
            return

        chunks = []
        end = len(self.history)
        while end > 0:
            start = self._find_transaction_start(end)
            chunks.append((start, end))
            end = start

        total_entries = len(self.history)
        num_tx = len(chunks)
        remove_from = len(self.history)
        for start, chunk_end in chunks:
            if num_tx <= 1:
                break
            over_entries = entries_enabled and total_entries > entries_limit
            over_tx = tx_enabled and num_tx > tx_limit
            if not (over_entries or over_tx):
                break
            remove_from = start
            total_entries -= chunk_end - start
            num_tx -= 1

        if remove_from < len(self.history):
            self.history = self.history[:remove_from]
            self.position = min(self.position, len(self.history))

    def purge_stores(self, store_ids):
        """Drop history entries belonging to stores that no longer exist."""
        if not store_ids or not self.history:
            return

        old_history = self.history
        old_position = self.position if self.position is not None else 0
        kept = [
            (idx, item)
            for idx, item in enumerate(old_history)
            if item[0] not in store_ids
        ]
        if len(kept) == len(old_history):
            return

        undo_store_id = self.store_id()

        def is_atom_marker(item):
            return item[0] == undo_store_id and item[1].type_name in (
                self.ATOM_START,
                self.ATOM_END,
            )

        # Compact away atom marker pairs that no longer enclose any actions.
        chrono = list(reversed(kept))
        keep_flags = [True] * len(chrono)
        atom_stack = []
        for pos, (_, item) in enumerate(chrono):
            if is_atom_marker(item):
                if item[1].type_name == self.ATOM_START:
                    atom_stack.append([pos, False])
                elif atom_stack:
                    start_pos, has_content = atom_stack.pop()
                    if not has_content:
                        keep_flags[start_pos] = False
                        keep_flags[pos] = False
                    elif atom_stack:
                        for entry in atom_stack:
                            entry[1] = True
                else:
                    keep_flags[pos] = False
            else:
                for entry in atom_stack:
                    entry[1] = True

        for start_pos, _ in atom_stack:
            keep_flags[start_pos] = False

        new_chrono = [pair for pos, pair in enumerate(chrono) if keep_flags[pos]]
        new_position = sum(1 for old_idx, _ in new_chrono if old_idx < old_position)
        self.history = [item for _, item in reversed(new_chrono)]
        self.position = min(new_position, len(self.history))

    def print(self):
        logger.debug(
            f"HISTORY -- position={self.position} atoms={self.atoms_open}"
        )
        for pos, h in enumerate(self.history):
            logger.debug(f"  {pos}: {h}")

    async def _record_entry(self, entry):
        if self.position == 0:
            yield self.action(
                self.PREPEND_HISTORY, value=entry, undoable=False
            )
        else:
            yield self.action(
                self.REPLACE_HISTORY,
                value=entry,
                position=self.position,
                undoable=False,
            )
            yield self.action(self.SET_POSITION, value=0, undoable=False)

    async def _flush_pending_atoms(self):
        for frame in self._pending_atoms:
            if frame["emitted"]:
                continue
            async with aclosing(self._record_entry(frame["start_entry"])) as gen:
                async for item in gen:
                    yield item
            frame["emitted"] = True

    async def record_store_creation(self, store):
        state_diff = {
            name: (None, value)
            for name, value in store.state().items()
        }
        action = store.action(Store.STORE_INIT)
        async with aclosing(
            self.record_action(store, action, state_diff, None)
        ) as gen:
            async for item in gen:
                yield item

    async def record_action(self, store, action, state_diff, previous):
        logger.debug(f"[store_action] {store.store_id()} {action}")
        if (
            action.type_name
            not in (UndoableStore.RESTORE_STATE, UndoHistory.UNDO, UndoHistory.REDO)
            and action.payload.get("undoable") is not False
        ):
            clean_diff = {}
            for state_var, state_values in state_diff.items():
                oldval, newval = state_values
                clean_diff[state_var] = (
                    oldval if not isinstance(oldval, Store) else StoreTag(oldval),
                    newval if not isinstance(newval, Store) else StoreTag(newval),
                )
            if "value" in action.payload and isinstance(action.payload["value"], Store):
                clean_payload = action.payload.copy()
                clean_payload["value"] = StoreTag(clean_payload["value"])
                action = store.action(action.type_name, **clean_payload)

            entry = [store.store_id(), action, clean_diff]
            is_self = store.store_id() == self.store_id()
            is_start = is_self and action.type_name == self.ATOM_START
            is_end = is_self and action.type_name == self.ATOM_END

            if is_start:
                self._pending_atoms.append({"start_entry": entry, "emitted": False})
                return
            if is_end:
                if not self._pending_atoms:
                    logger.warning("[undo] ATOM_END without matching ATOM_START")
                    return
                frame = self._pending_atoms.pop()
                if not frame["emitted"]:
                    return
            elif not clean_diff and action.type_name not in (
                Store.STORE_INIT,
                Store.STORE_DELETE,
            ):
                logger.debug(
                    f"[undo] Skipping no-op action {store.store_id()} {action.type_name}"
                )
                return

            if not is_end:
                async with aclosing(self._flush_pending_atoms()) as gen:
                    async for item in gen:
                        yield item
            async with aclosing(self._record_entry(entry)) as gen:
                async for item in gen:
                    yield item
            self._trim_history()

    @saga
    def undoable_action(self, action, state_diff, previous):
        if action.type_name not in (self.ATOM_START, self.ATOM_END):
            return None
        if self.manager is not None and self.manager.suppressed:
            return None
        return self._record_own_action(action, state_diff, previous)

    async def _record_own_action(self, action, state_diff, previous):
        async with aclosing(
            self.record_action(self, action, state_diff, previous)
        ) as gen:
            async for item in gen:
                yield item

    @reducer("atoms_open")
    def atom_start(self, action, state, previous):
        return previous + 1

    @reducer("atoms_open")
    def atom_end(self, action, state, previous):
        return max(0, previous - 1)

    @reducer("history")
    def prepend_history(self, action, state, previous):
        value = action.payload.get("value")
        return [value] + previous

    @reducer("history")
    def replace_history(self, action, state, previous):
        value = action.payload.get("value")
        position = action.payload.get("position")
        return [value] + previous[position:]

    @reducer("history")
    def trim_history(self, action, state, previous):
        position = action.payload.get("position")
        return previous[position + 1 :]

    def _is_atom_marker(self, store_id, action):
        return (
            store_id == self.store_id()
            and action.type_name in (self.ATOM_START, self.ATOM_END)
        )

    def _action_label(self, action):
        if self.manager is not None:
            return self.manager.action_label(action)
        return _default_action_label(action)

    def _next_undo_transaction(self):
        if self.position >= len(self.history):
            return None

        actions_count = 1
        atoms_open = self.atoms_open
        label = None
        fallback = None

        for hist_item in self.history[self.position:]:
            hist_store, hist_action, _ = hist_item
            is_marker = self._is_atom_marker(hist_store, hist_action)
            if not is_marker and fallback is None:
                fallback = self._action_label(hist_action)

            if is_marker and hist_action.type_name == UndoHistory.ATOM_END:
                atoms_open += 1
            elif is_marker and hist_action.type_name == UndoHistory.ATOM_START:
                atoms_open -= 1
            if atoms_open == 0:
                payload_label = (hist_action.payload or {}).get("label")
                if payload_label:
                    label = str(payload_label)
                break
            actions_count += 1

        if label is None:
            label = fallback or "Edit"
        return actions_count, label

    def _next_redo_transaction(self):
        if self.position <= 0:
            return None

        actions_count = 1
        atoms_open = self.atoms_open
        label = None
        fallback = None
        position = self.position - 1

        for hist_item in self.history[position::-1]:
            hist_store, hist_action, _ = hist_item
            is_marker = self._is_atom_marker(hist_store, hist_action)
            if not is_marker and fallback is None:
                fallback = self._action_label(hist_action)

            if is_marker and hist_action.type_name == UndoHistory.ATOM_END:
                atoms_open -= 1
            elif is_marker and hist_action.type_name == UndoHistory.ATOM_START:
                payload_label = (hist_action.payload or {}).get("label")
                if payload_label:
                    label = str(payload_label)
                atoms_open += 1
            if atoms_open == 0:
                break
            actions_count += 1

        if label is None:
            label = fallback or "Edit"
        return actions_count, label

    def next_undo_label(self):
        transaction = self._next_undo_transaction()
        return transaction[1] if transaction else None

    def next_redo_label(self):
        transaction = self._next_redo_transaction()
        return transaction[1] if transaction else None

    @saga
    async def undo_atom(self, action, state_diff, previous):
        if action.type_name != UndoHistory.UNDO:
            return

        position = self.position
        transaction = self._next_undo_transaction()
        if transaction is None:
            logger.warning("[undo] Attempt to undo past the end of history")
            return
        actions_count, action_name = transaction

        self._hud_write(f"Undo: {action_name}")

        for loopnum in range(actions_count):
            state_diff = {"position": (position, position + 1)}
            position += 1

            async with aclosing(
                self.undo_redo_action(action, state_diff, previous)
            ) as gen:
                try:
                    async for item in gen:
                        yield item
                finally:
                    pass

            if self.atoms_open <= 0:
                keep_going = False

    @saga
    async def redo_atom(self, action, state_diff, previous):
        if action.type_name != UndoHistory.REDO:
            return

        position = self.position - 1
        transaction = self._next_redo_transaction()
        if transaction is None:
            logger.warning("[redo] Attempt to redo with nothing undone")
            return
        actions_count, action_name = transaction

        self._hud_write(f"Redo: {action_name}")

        for loopnum in range(actions_count):
            state_diff = {"position": (position - 1, position)}
            position -= 1

            async with aclosing(
                self.undo_redo_action(action, state_diff, previous)
            ) as gen:
                try:
                    async for item in gen:
                        yield item
                finally:
                    pass

            if self.atoms_open <= 0:
                keep_going = False

    async def undo_redo_action(self, action, state_diff, previous):
        old_position, new_position = state_diff[UndoHistory.POSITION]

        if new_position is None or new_position > len(self.history):
            return

        if action.type_name == UndoHistory.UNDO:
            hist_item = self.history[old_position]
        else:
            hist_item = self.history[new_position]

        xdo_target_id = hist_item[0]
        xdo_action = hist_item[1]
        xdo_state_diff = hist_item[2]

        logger.debug(
            f"[undo/redo] {action.type_name} {xdo_target_id} {xdo_action.type_name}"
        )
        xdo_target = Store.find_store(xdo_target_id)

        if (action.type_name == UndoHistory.UNDO and xdo_action.type_name == Store.STORE_INIT) or (
            action.type_name == UndoHistory.REDO and xdo_action.type_name == Store.STORE_DELETE
        ):
            await xdo_target.delete(undoable=False)
        else:
            if not xdo_target:
                logger.debug(f"[undo/redo] No store {xdo_target_id}, building")
                if action.type_name == UndoHistory.UNDO:
                    state_element = 0
                else:
                    state_element = 1

                type_id, obj_id = xdo_target_id.split(":")
                store_factories = (
                    self.manager.store_factories if self.manager is not None else {}
                )
                type_ctor = store_factories.get(type_id)
                if not type_ctor:
                    logger.debug(
                        f"[undo/redo] early exit 3 {action.type_name} {xdo_action.type_name} {xdo_target_id}"
                    )
                    return

                kwargs = {
                    "id": obj_id,
                    **{k: v[state_element] for k, v in xdo_state_diff.items()},
                }
                if self.manager is not None:
                    with self.manager.suppress():
                        xdo_target = type_ctor(**kwargs)
                        await asyncio.sleep(0)
                else:
                    xdo_target = type_ctor(**kwargs)
                if xdo_action.type_name == Store.STORE_DELETE:
                    raw_diff = xdo_action.payload.get("state_diff") or {}
                    xdo_state_diff = {
                        state_var: tuple(
                            StoreTag(state_val) if isinstance(state_val, Store) else state_val
                            for state_val in state_values
                        )
                        for state_var, state_values in raw_diff.items()
                    }

            restore = xdo_target.action(
                UndoableStore.RESTORE_STATE,
                trigger=action,
                action=xdo_action,
                state_diff=xdo_state_diff,
            )
            logger.debug(f"[undo/redo] restore={restore}")
            yield restore

        if new_position == 0 and action.type_name == UndoHistory.UNDO:
            yield self.action(
                UndoHistory.PREPEND_HISTORY, value=hist_item, undoable=False
            )
            logger.debug("[undo/redo] setting position to 1")
            yield self.action(UndoHistory.SET_POSITION, value=1, undoable=False)
        else:
            logger.debug(f"[undo/redo] setting position to {new_position}")
            yield self.action(
                UndoHistory.SET_POSITION, value=new_position, undoable=False
            )


class UndoManager:
    """Application-level undo service routing actions to per-scope histories."""

    def __init__(
        self,
        hud_callback=None,
        active_scope_provider=None,
        action_labels=None,
        max_history_entries=UndoHistory.default_max_history_entries,
        max_history_transactions=UndoHistory.default_max_history_transactions,
    ):
        self.hud_callback = hud_callback
        self._active_scope_provider = active_scope_provider
        self.action_labels = dict(action_labels or {})
        self.max_history_entries = max_history_entries
        self.max_history_transactions = max_history_transactions
        self._active_scope = None
        self._suppress_depth = 0
        self._histories = weakref.WeakKeyDictionary()
        self.store_types = {}
        self.store_factories = {}
        self.sagas = {}

    @property
    def suppressed(self):
        return self._suppress_depth > 0

    def action_label(self, action):
        override = self.action_labels.get(action.type_name)
        if override is not None:
            return override
        return _default_action_label(action)

    def suppress_begin(self):
        self._suppress_depth += 1

    def suppress_end(self):
        self._suppress_depth = max(0, self._suppress_depth - 1)

    @contextmanager
    def suppress(self):
        self.suppress_begin()
        try:
            yield
        finally:
            self.suppress_end()

    @property
    def active_scope(self):
        if self._active_scope_provider is not None:
            return self._active_scope_provider()
        return self._active_scope

    @active_scope.setter
    def active_scope(self, scope):
        self._active_scope = scope

    def set_active_scope_provider(self, provider):
        self._active_scope_provider = provider

    @property
    def active_history(self):
        scope = self.active_scope
        if scope is None:
            return None
        return self.history_for(scope)

    def scope_for(self, obj):
        if obj is None:
            return self.active_scope
        if isinstance(obj, UndoHistory):
            return obj.scope
        if isinstance(obj, UndoScope):
            return obj
        owner = getattr(obj, "undo_scope", _MISSING)
        if owner is not _MISSING:
            if owner is None:
                return self.active_scope
            return owner
        return obj

    def history_for(self, obj):
        scope = self.scope_for(obj)
        if scope is None:
            return None
        history = self._histories.get(scope)
        if history is None:
            history = UndoHistory(manager=self, scope=scope)
            self._histories[scope] = history
        return history

    def drop_scope(self, scope):
        if isinstance(scope, UndoHistory):
            scope = scope.scope
        else:
            scope = self.scope_for(scope)
        if scope is None:
            return
        history = self._histories.pop(scope, None)
        if history is not None:
            history.reset()
        if self._active_scope is scope:
            self._active_scope = None

    def clear(self):
        for history in list(self._histories.values()):
            history.reset()
        self._histories.clear()

    @asynccontextmanager
    async def atom(self, label=None, scope=None):
        history = self.history_for(scope) if scope is not None else self.active_history
        if history is None or getattr(history, "atoms_open", 0) > 0:
            yield
            return
        async with history.atom(label):
            yield

    async def record_new_store(self, store, scope=None):
        await asyncio.sleep(0)
        history = self.history_for(scope) if scope is not None else self.history_for(store)
        if history is None or not getattr(store, "store_undoable", True):
            return False
        async with aclosing(history.record_store_creation(store)) as gen:
            async for item in gen:
                if item is not None:
                    await item.target.dispatch(item)
        return True

    async def undo(self, scope=None):
        history = self.history_for(scope) if scope is not None else self.active_history
        if history is None or history.position >= len(history.history):
            return False
        await history.dispatch_action(UndoHistory.UNDO)
        return True

    async def redo(self, scope=None):
        history = self.history_for(scope) if scope is not None else self.active_history
        if history is None or history.position <= 0:
            return False
        await history.dispatch_action(UndoHistory.REDO)
        return True

    def monitor(self, store_type, factory=None):
        if store_type.store_type in self.store_types:
            return
        self.store_types[store_type.store_type] = store_type
        self.store_factories[store_type.store_type] = factory or store_type
        self.sagas[store_type.store_type] = store_type.install_saga(
            self.route_store_action, on_store_init=True
        )

    def route_store_action(self, store, action, state_diff, previous):
        if self.suppressed:
            return None
        if action.type_name in (
            UndoableStore.RESTORE_STATE,
            UndoHistory.UNDO,
            UndoHistory.REDO,
        ):
            return None
        if action.payload.get("undoable") is False:
            return None
        history = self.history_for(store)
        if history is None:
            logger.debug(
                f"[undo] no scope for store {store.store_id()} action {action}"
            )
            return None
        return self._route_action(store, action, state_diff, previous, history)

    async def _route_action(self, store, action, state_diff, previous, history):
        async for item in history.record_action(store, action, state_diff, previous):
            yield item
