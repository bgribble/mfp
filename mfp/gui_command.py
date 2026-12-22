import asyncio
import functools
import inspect
from datetime import datetime

from carp.service import apiclass, noresp


def suppress_undo_history(fn):
    """Main-process -> GUI updates must not create undo history entries."""

    @functools.wraps(fn)
    def sync_wrapper(*args, **kwargs):
        from .gui_main import MFPGUI

        appwin = MFPGUI().appwin
        if appwin is None or not hasattr(appwin, "undo_manager"):
            return fn(*args, **kwargs)
        with appwin.undo_manager.suppress():
            return fn(*args, **kwargs)

    @functools.wraps(fn)
    async def async_wrapper(*args, **kwargs):
        from .gui_main import MFPGUI

        appwin = MFPGUI().appwin
        if appwin is None or not hasattr(appwin, "undo_manager"):
            return await fn(*args, **kwargs)
        with appwin.undo_manager.suppress():
            return await fn(*args, **kwargs)

    if inspect.iscoroutinefunction(fn):
        return async_wrapper
    return sync_wrapper


@apiclass
class GUICommand:
    def ready(self):
        from .gui_main import MFPGUI

        if MFPGUI().appwin is not None and MFPGUI().appwin.ready():
            return True
        else:
            return False

    @noresp
    def log_write(self, msg, level):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        window = MFPGUI().appwin
        if window:
            MFPGUI().appwin.log_write(msg, level)
        else:
            print(msg)

    def dsp_info(self, info):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().appwin.dsp_info = info

    def console_set_prompt(self, prompt):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().appwin.console_manager.ps1 = prompt
        return True

    def console_show_prompt(self, prompt):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().appwin.console_show_prompt(prompt)
        return True

    def console_write(self, msg, bring_to_front=False):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().appwin.console_write(msg, bring_to_front)

    def hud_write(self, msg):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().appwin.hud_write(msg)

    def finish(self):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().finish()

    @suppress_undo_history
    def command(self, obj_id, action, args):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        obj = MFPGUI().recall(obj_id)
        obj.command(action, args)

    async def cmd_get_input(self, prompt, default, filename, space=True):
        from .gui_main import MFPGUI

        event = asyncio.Event()
        result = []

        async def cb(response):
            result.append(response)
            event.set()

        await MFPGUI().appwin.cmd_get_input(prompt, cb, default, filename, space)

        try:
            await event.wait()
        except asyncio.exceptions.CancelledError:
            pass

        if result:
            return result[0]
        return None

    @suppress_undo_history
    async def configure(self, obj_id, params=None, **kwparams):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        obj = MFPGUI().recall(obj_id)
        if params is not None:
            await obj.configure(params)
        else:
            prms = obj.synced_params()
            for k, v in kwparams.items():
                prms[k] = v
            await obj.configure(prms)

    @suppress_undo_history
    async def create(self, obj_type, obj_args, obj_id, parent_id, params):
        from mfp import log

        from .gui.base_element import BaseElement
        from .gui.button_element import (
            BangButtonElement,
            ToggleButtonElement,
            ToggleIndicatorElement,
        )
        from .gui.enum_element import EnumElement
        from .gui.message_element import MessageElement, PatchMessageElement
        from .gui.patch_display import PatchDisplay
        from .gui.plot_element import PlotElement
        from .gui.processor_element import ProcessorElement
        from .gui.slidemeter_element import BarMeterElement, DialElement, FaderElement
        from .gui.text_element import TextElement
        from .gui.via_element import (
            ReceiveSignalViaElement,
            ReceiveViaElement,
            SendSignalViaElement,
            SendViaElement,
        )
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()

        elementtype = params.get("display_type", "processor")

        ctors = {
            "processor": ProcessorElement,
            "message": MessageElement,
            "patch_message": PatchMessageElement,
            "text": TextElement,
            "enum": EnumElement,
            "plot": PlotElement,
            "slidemeter": FaderElement,
            "fader": FaderElement,
            "barmeter": BarMeterElement,
            "dial": DialElement,
            "patch": PatchDisplay,
            "sendvia": SendViaElement,
            "recvvia": ReceiveViaElement,
            "sendsignalvia": SendSignalViaElement,
            "recvsignalvia": ReceiveSignalViaElement,
            "toggle": ToggleButtonElement,
            "button": BangButtonElement,
            "indicator": ToggleIndicatorElement,
        }
        element_cls = ctors.get(elementtype, ProcessorElement)
        if element_cls:
            o = element_cls.build(
                MFPGUI().appwin,
                params.get("position_x", 0),
                params.get("position_y", 0),
                undoable=False,
            )
            o.obj_id = obj_id
            o.parent_id = parent_id
            o.obj_type = obj_type
            o.obj_args = obj_args
            o.obj_state = BaseElement.OBJ_COMPLETE

            if isinstance(o, BaseElement):
                parent = MFPGUI().recall(o.parent_id)
                layer = None
                if isinstance(parent, PatchDisplay):
                    # 'layername' is the correct param, 'layer' for back compat
                    layername = params.get("layername") or params.get("layer")
                    if layername:
                        layer = parent.find_layer(layername)

                    if not layer:
                        layer = parent.selected_layer or parent.layers[0]
                    if not layer:
                        log.debug(f"[create] NO LAYER! {params} {parent}")
                    o.container = layer
                    layer.add(o)
                elif isinstance(parent, BaseElement):
                    # FIXME: don't hardcode GOP offsets
                    if not parent.export_x:
                        log.debug(
                            f"[create] parent {parent.scope.name}.{parent.name} has no export_x"
                        )
                    o.editable = False
                    o.container = parent
                    parent.children.add(o)
                    if not parent.layer:
                        log.debug(f"[create] NO PARENT LAYER! {params} {parent}")
                    layer = parent.layer
                    parent.layer.add(o, container=parent)
                if layer:
                    params["layername"] = layer.name
                if layer is not None:
                    o._undo_scope = layer.patch
                elif isinstance(parent, PatchDisplay):
                    o._undo_scope = parent
                elif parent is not None:
                    o._undo_scope = getattr(parent, "undo_scope", None)
                await o.configure(params)
                MFPGUI().appwin.register(o)
            else:
                await o.configure(params)

            MFPGUI().remember(o)
            MFPGUI().appwin.refresh(o)
            await o.update()
            await MFPGUI().appwin.signal_emit("created", o)
        else:
            log.debug(f"[create] no ctor found for {elementtype}")

    @suppress_undo_history
    async def connect(self, obj_1_id, obj_1_port, obj_2_id, obj_2_port):
        from mfp import log

        from .gui.connection_element import ConnectionElement
        from .gui.patch_display import PatchDisplay
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()

        obj_1 = MFPGUI().recall(obj_1_id)
        obj_2 = MFPGUI().recall(obj_2_id)

        if obj_1 is None or obj_2 is None:
            log.debug(
                "ERROR: connect: obj_1 (id=%s) --> %s, obj_2 (id=%s) --> %s"
                % (obj_1_id, obj_1, obj_2_id, obj_2)
            )
            return None
        elif isinstance(obj_1, PatchDisplay) or isinstance(obj_2, PatchDisplay):
            log.debug(
                "Trying to connect a PatchDisplay (%s [%s] --> %s [%s])"
                % (obj_1.obj_name, obj_1_id, obj_2.obj_name, obj_2_id)
            )
            return None

        for conn in obj_1.connections_out:
            if conn.port_1 == obj_1_port and conn.obj_2 == obj_2 and conn.port_2 == obj_2_port:
                return

        c = ConnectionElement.build(
            MFPGUI().appwin,
            obj_1=obj_1,
            port_1=obj_1_port,
            obj_2=obj_2,
            port_2=obj_2_port,
            undoable=False,
        )
        await c.connect()

        MFPGUI().appwin.register(c)
        obj_1.connections_out.append(c)
        obj_2.connections_in.append(c)
        await c.update()

    @suppress_undo_history
    async def disconnect(self, obj_1_id, obj_1_port, obj_2_id, obj_2_port):
        from mfp import log

        from .gui.patch_display import PatchDisplay
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()

        obj_1 = MFPGUI().recall(obj_1_id)
        obj_2 = MFPGUI().recall(obj_2_id)

        if obj_1 is None or obj_2 is None:
            log.debug(
                "ERROR: disconnect: obj_1 (id=%s) --> %s, obj_2 (id=%s) --> %s"
                % (obj_1_id, obj_1, obj_2_id, obj_2)
            )
            return None
        if isinstance(obj_1, PatchDisplay) or isinstance(obj_2, PatchDisplay):
            log.debug(
                "Trying to disconnect a PatchDisplay (%s [%s] --> %s [%s])"
                % (obj_1.obj_name, obj_1_id, obj_2.obj_name, obj_2_id)
            )
            return None

        target_connection = None
        for conn in obj_1.connections_out:
            if conn.port_1 == obj_1_port and conn.obj_2 == obj_2 and conn.port_2 == obj_2_port:
                target_connection = conn
                break
        if target_connection:
            await target_connection.delete(delete_obj=False, undoable=False)

    @suppress_undo_history
    async def delete(self, obj_id):
        from .gui.patch_display import PatchDisplay
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()

        obj = MFPGUI().recall(obj_id)
        if isinstance(obj, PatchDisplay):
            await MFPGUI().appwin.patch_close(obj, delete_obj=False, allow_quit=False)
        elif obj is not None:
            await obj.delete(delete_obj=False, undoable=False)

    async def select(self, obj_id, layer_name=None):
        from .gui.patch_display import PatchDisplay
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        obj = MFPGUI().recall(obj_id)
        if isinstance(obj, PatchDisplay) and len(obj.layers) > 0:
            layer = obj.layers[0]
            if layer_name:
                layer = next((l for l in obj.layers if l.name == layer_name), None)
            MFPGUI().appwin.layer_select(layer)
        else:
            await MFPGUI().appwin.select(obj)

    def load_start(self):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().appwin.load_start()

    def load_complete(self):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().appwin.load_complete()

    def set_undeletable(self, val):
        from .gui_main import MFPGUI

        MFPGUI().appwin.last_activity_time = datetime.now()
        MFPGUI().appwin.deletable = val

    async def signal_emit(self, signal_name, *args):
        from .gui_main import MFPGUI

        await MFPGUI().appwin.signal_emit(signal_name, *args)

    def clear(self):
        pass
