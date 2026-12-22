from contextlib import aclosing, asynccontextmanager, contextmanager

from flopsy.action import Action
from flopsy.reducer import reducer
from flopsy.saga import saga
from flopsy.store import Store

from mfp import log
from mfp.gui_main import MFPGUI


class StoreTag:
    def __init__(self, store):
        self.store_id = store.store_id()


class UndoableStore(Store):
    # implementations must define store_type
    store_type = None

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

    def __init__(self):
        self.position = None
        self.history = []
        self.atoms_open = 0
        self._suppress_depth = 0

        self.sagas = {}
        self.store_types = {}
        self.store_factories = {}

        super().__init__()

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

    def monitor(self, store_type, factory=None):
        if store_type.store_type in self.store_types:
            return
        self.store_types[store_type.store_type] = store_type
        self.store_factories[store_type.store_type] = factory or store_type
        self.sagas[store_type.store_type] = store_type.install_saga(
            self.store_action, on_store_init=True
        )

    def print(self):
        log.debug(f"HISTORY -- position={self.position} atoms={self.atoms_open}")
        for pos, h in enumerate(self.history):
            log.debug(f"  {pos}: {h}")

    async def store_action(self, store, action, state_diff, previous):
        if self._suppress_depth > 0:
            return
        log.debug(f"[store_action] {store.store_id()} {action}")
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

            if (
                self.position == 0
                and action.type_name == self.ATOM_END
                and self.history[0][1].type_name == self.ATOM_START
            ):
                # Remove an ATOM_START/ATOM_END pair (they are a no-op)
                yield self.action(self.TRIM_HISTORY, position=self.position, undoable=False)
            elif self.position == 0:
                yield self.action(
                    self.PREPEND_HISTORY,
                    value=[store.store_id(), action, clean_diff],
                    undoable=False,
                )
            else:
                yield self.action(
                    self.REPLACE_HISTORY,
                    value=[store.store_id(), action, clean_diff],
                    position=self.position,
                    undoable=False,
                )
                yield self.action(self.SET_POSITION, value=0, undoable=False)

    @saga
    async def undoable_action(self, action, state_diff, previous):
        from contextlib import aclosing

        async with aclosing(self.store_action(self, action, state_diff, previous)) as gen:
            try:
                async for item in gen:
                    yield item
            finally:
                pass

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

    @saga
    async def undo_atom(self, action, state_diff, previous):
        if action.type_name != UndoHistory.UNDO:
            return

        actions_count = 1
        position = self.position
        atoms_open = self.atoms_open

        if position >= len(self.history):
            log.warning("[undo] Attempt to undo past the end of history")
            return

        action_name = self.history[position][1].type_name

        for hist_item in self.history[position:]:
            hist_store, hist_action, hist_diff = hist_item
            if hist_action.type_name == UndoHistory.ATOM_END:
                atoms_open += 1
            elif hist_action.type_name == UndoHistory.ATOM_START:
                atoms_open -= 1
            if atoms_open == 0:
                if "label" in hist_action.payload:
                    action_name = hist_action.payload.get("label")
                break
            actions_count += 1

        MFPGUI().appwin.hud_write(f"Undo: {action_name}")

        for loopnum in range(actions_count):
            state_diff = {"position": (position, position + 1)}
            position += 1

            async with aclosing(self.undo_redo_action(action, state_diff, previous)) as gen:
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

        actions_count = 1
        position = self.position - 1
        atoms_open = self.atoms_open

        if position < 0:
            log.warning("[redo] Attempt to redo with nothing undone")
            return

        action_name = self.history[position][1].type_name

        for hist_item in self.history[position:0:-1]:
            hist_store, hist_action, hist_diff = hist_item
            if hist_action.type_name == UndoHistory.ATOM_END:
                atoms_open -= 1
            elif hist_action.type_name == UndoHistory.ATOM_START:
                if "label" in hist_action.payload:
                    action_name = hist_action.payload.get("label")
                atoms_open += 1
            if atoms_open == 0:
                break
            actions_count += 1

        MFPGUI().appwin.hud_write(f"Redo: {action_name}")

        for loopnum in range(actions_count):
            state_diff = {"position": (position - 1, position)}
            position -= 1

            async with aclosing(self.undo_redo_action(action, state_diff, previous)) as gen:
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

        log.debug(f"[undo/redo] {action.type_name} {xdo_target_id} {xdo_action.type_name}")
        xdo_target = Store.find_store(xdo_target_id)

        if (action.type_name == UndoHistory.UNDO and xdo_action.type_name == Store.STORE_INIT) or (
            action.type_name == UndoHistory.REDO and xdo_action.type_name == Store.STORE_DELETE
        ):
            await xdo_target.delete(undoable=False)
        else:
            if not xdo_target:
                log.debug(f"[undo/redo] No store {xdo_target_id}, building")
                if action.type_name == UndoHistory.UNDO:
                    state_element = 0
                else:
                    state_element = 1

                type_id, obj_id = xdo_target_id.split(":")
                type_ctor = self.store_factories.get(type_id)
                if not type_ctor:
                    log.debug(
                        f"[undo/redo] early exit 3 {action.type_name} {xdo_action.type_name} {xdo_target_id}"
                    )
                    return

                kwargs = {"id": obj_id, **{k: v[state_element] for k, v in xdo_state_diff.items()}}
                xdo_target = type_ctor(**kwargs)
                if xdo_action.type_name == Store.STORE_DELETE:
                    xdo_state_diff = xdo_action.payload.get("state_diff")

            restore = xdo_target.action(
                UndoableStore.RESTORE_STATE,
                trigger=action,
                action=xdo_action,
                state_diff=xdo_state_diff,
            )
            log.debug(f"[undo/redo] restore={restore}")
            yield restore

        if new_position == 0 and action.type_name == UndoHistory.UNDO:
            yield self.action(UndoHistory.PREPEND_HISTORY, value=hist_item, undoable=False)
            log.debug(f"[undo/redo] setting position to 1")
            yield self.action(UndoHistory.SET_POSITION, value=1, undoable=False)
        else:
            log.debug(f"[undo/redo] setting position to {new_position}")
            yield self.action(UndoHistory.SET_POSITION, value=new_position, undoable=False)
