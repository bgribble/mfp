"""
mfp_command.py -- API to send commands to the main MFP process

Copyright (c) Bill Gribble <grib@billgribble.com>
"""

import json

from carp.service import apiclass, noresp

from mfp import log

from .bang import Bang, Unbound
from .method import MethodCall
from .patch import Patch
from .processor import Processor


@apiclass
class MFPCommand:
    async def create(self, objtype, initargs, patch_name, scope_name, obj_name, params=None):
        from .mfp_app import MFPApp
        patch = MFPApp().patches.get(patch_name)
        scope = patch.scopes.get(scope_name) or patch.default_scope

        obj = await MFPApp().create(objtype, initargs, patch, scope, obj_name, params or {})
        if obj is None:
            log.warning(f"Failed to create object {objtype} {initargs} {patch} {scope} {obj_name} {params}")
            return None
        elif isinstance(obj, dict):
            log.warning(f"Error in creating {objtype} {obj}")
            return obj

        new_params = {
            **(params or {}), **obj.gui_params
        }
        create_params = {
            **new_params,
            'properties': obj.properties
        }
        obj.set_gui_params(create_params)
        return create_params

    async def create_export_gui(self, obj_id):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Patch):
            await obj.create_export_gui()
            return True
        return False

    def connect(self, obj_1_id, obj_1_port, obj_2_id, obj_2_port, show_gui=True):
        from .mfp_app import MFPApp
        obj_1 = MFPApp().recall(obj_1_id)
        obj_2 = MFPApp().recall(obj_2_id)
        if isinstance(obj_1, Processor) and isinstance(obj_2, Processor):
            return obj_1.connect(obj_1_port, obj_2, obj_2_port, show_gui=show_gui)
        else:
            log.debug(f"[connect] can't connect {obj_1} {obj_1_id}:{obj_1_port} --> {obj_2} {obj_2_id}:{obj_2_port}")
        return None

    def disconnect(self, obj_1_id, obj_1_port, obj_2_id, obj_2_port, show_gui=True):
        from .mfp_app import MFPApp
        obj_1 = MFPApp().recall(obj_1_id)
        obj_2 = MFPApp().recall(obj_2_id)

        if isinstance(obj_1, Processor) and isinstance(obj_2, Processor):
            return obj_1.disconnect(obj_1_port, obj_2, obj_2_port, show_gui=show_gui)
        else:
            log.debug(f"[disconnect] can't disconnect {obj_1} {obj_1_id}:{obj_1_port} --> {obj_2} {obj_2_id}:{obj_2_port}")
        return None

    @noresp
    async def dsp_response(self, obj_id, resp_type, resp_value):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            try:
                parsed_val = json.loads(resp_value)
                await obj.send((resp_type, parsed_val), -1)
            except Exception as e:
                log.error(f"[dsp_response] Sending to obj {obj.name} (id={obj_id}) type={resp_type} value='{resp_value}'... error {e}")

    @noresp
    async def send_bang(self, obj_id, port):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            await obj.send(Bang, port)
        return True

    @noresp
    async def send(self, obj_id, port, data):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            await obj.send(data, port)
        return True

    @noresp
    async def send_to_output(self, obj_id, port, data):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            await obj.send(
                MethodCall("add_output", port, data),
                port
            )
        return True

    @noresp
    async def send_midi(self, obj_id, port, data):
        from .mfp_app import MFPApp
        from .midi import from_lv2

        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            await obj.send(from_lv2(data), port)
        return True

    @noresp
    async def send_midi_to_output(self, obj_id, port, data):
        from .mfp_app import MFPApp
        from .midi import from_lv2
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            await obj.send(
                MethodCall("add_output", port, from_lv2(data)),
                port
            )
        return True

    @noresp
    async def eval_and_send(self, obj_id, port, message):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            msg = obj.parse_obj(message)
            await obj.send(msg, port)
        return True

    @noresp
    async def send_methodcall(self, obj_id, port, method, *args, **kwargs):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        m = MethodCall(method, *args, **kwargs)
        if isinstance(obj, Processor):
            await obj.send(m, port)

    async def delete(self, obj_id):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            await obj.delete()

    @noresp
    def set_params(self, obj_id, params):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            obj.set_gui_params(params)

    def set_gui_created(self, obj_id, value):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            obj.gui_created = value

    @noresp
    def set_do_onload(self, obj_id, value):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            obj.do_onload = value

    def get_info(self, obj_id):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            return dict(num_inlets=len(obj.inlets),
                        num_outlets=len(obj.outlets),
                        dsp_inlets=obj.dsp_inlets,
                        dsp_outlets=obj.dsp_outlets)
        return {}

    def get_connections(self, obj_id):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)

        cin = {}
        cout = {}

        for portnum, connections in enumerate(obj.connections_in):
            conns = []
            for src_obj, src_port in connections:
                is_dsp = src_port in src_obj.dsp_outlets
                conns.append((src_obj.obj_id, src_port, is_dsp))
            cin[portnum] = conns

        for portnum, connections in enumerate(obj.connections_out):
            conns = []
            for src_obj, src_port in connections:
                is_dsp = portnum in obj.dsp_outlets
                conns.append((src_obj.obj_id, src_port, is_dsp))
            cout[portnum] = conns
        return [cin, cout]

    def get_tooltip(self, obj_id, direction=None, portno=None, details=False):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            return obj.tooltip(direction, portno, details)
        else:
            return ''

    def get_tooltip_info(self, obj_id, direction=None, portno=None, details=False):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if isinstance(obj, Processor):
            return obj.tooltip_info(direction, portno, details)
        else:
            return ''

    def get_buffer_info(self):
        from mfp.buffer_info import BufferInfo
        from mfp.builtins.buffer import Buffer
        response = []
        for shm_id, buf in Buffer.registry.items():
            response.append(dict(
                proc_name=buf.name,
                proc_id=buf.obj_id,
                buf_info=BufferInfo(
                    buf_id=buf.buf_id,
                    size=buf.size,
                    channels=buf.channels,
                    offset=buf.buf_offset,
                    rate=buf.rate,
                    file_name=buf.file_name,
                )
            ))
        return response

    def get_property_defs(self, obj_id):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        return obj.property_defs

    @noresp
    def log_write(self, msg):
        from .mfp_app import MFPApp
        if log.log_force_console:
            print('console:', msg)
        MFPApp().gui_command.log_write(msg)

    async def console_eval(self, cmd):
        from .mfp_app import MFPApp
        return await MFPApp().console.runsource(cmd)

    @noresp
    def add_scope(self, patch_id, scope_name):
        from .mfp_app import MFPApp
        patch = MFPApp().recall(patch_id)
        patch.add_scope(scope_name)

    @noresp
    def rename_scope(self, patch_id, old_name, new_name):
        from .mfp_app import MFPApp
        patch = MFPApp().recall(patch_id)
        scope = patch.scopes.get(old_name)
        if scope:
            scope.name = new_name
        # FIXME merge scopes if changing to a used name?
        # FIXME signal send/receive objects to flush and re-resolve

    @noresp
    def rename_obj(self, obj_id, new_name):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)
        if not isinstance(obj, Processor):
            log.debug(f"Cannot find object for {obj_id} to rename to {new_name}")
            return
        obj.rename(new_name)

    @noresp
    def set_scope(self, obj_id, scope_name):
        from .mfp_app import MFPApp
        obj = MFPApp().recall(obj_id)

        if obj is None or isinstance(obj, MFPApp):
            log.debug(f"Cannot find object for {obj_id} to set scope to {scope_name}")
            return

        scope = obj.patch.scopes.get(scope_name)
        if scope is None:
            scope = obj.patch.add_scope(scope_name)
        obj.assign(obj.patch, scope, obj.name)

    async def open_file(self, file_name, context=None, **kwargs):
        from .mfp_app import MFPApp
        patch = await MFPApp().open_file(file_name, **kwargs)
        return patch.obj_id

    @noresp
    async def save_file(self, patch_name, file_name):
        from .mfp_app import MFPApp
        patch = MFPApp().patches.get(patch_name)
        if patch:
            await patch.save_file(file_name)

    @noresp
    async def show_editor(self, obj_id, show):
        from .mfp_app import MFPApp
        patch = MFPApp().objects.get(obj_id)
        if not isinstance(patch, Patch):
            log.warning(f"show_editor: error: obj_id={obj_id}, obj={patch} is not a patch")
        elif show:
            await patch.create_gui()
        else:
            await patch.delete_gui()

    async def signal_emit(self, signal_name, obj_id, *args):
        from .mfp_app import MFPApp
        if obj_id is None:
            await MFPApp().signal_emit(signal_name, *args)
        else:
            target = MFPApp().objects.get(obj_id)
            await target.signal_emit(signal_name, *args)

    @noresp
    async def save_lv2(self, patch_name, plugin_name):
        from .mfp_app import MFPApp
        patch = MFPApp().patches.get(patch_name)
        file_name = plugin_name + ".mfp"
        if patch:
            await patch.save_lv2(plugin_name, file_name)

    def clipboard_copy(self, pointer_pos, objlist):
        from .mfp_app import MFPApp
        return MFPApp().clipboard_copy(pointer_pos, objlist)

    def clipboard_paste(self, json_txt, patch_id, scope_name, mode, layer_name=None):
        from .mfp_app import MFPApp
        patch = MFPApp().recall(patch_id)
        scope = patch.scopes.get(scope_name)
        return MFPApp().clipboard_paste(
            json_txt, patch, scope, mode, layer_name=layer_name
        )

    def open_context(self, node_id, context_id, owner_pid, samplerate):
        from .dsp_object import DSPContext
        from .mfp_app import MFPApp
        try:
            exec_name = open(f"/proc/{owner_pid:d}/cmdline", "r").read().split("\x00")[0]
            ctxt_name = f"{exec_name.split('/')[-1]}_{owner_pid}_{context_id}"
            log.debug(f"open_context: new context, name={ctxt_name}")
        except Exception:
            ctxt_name = ""

        if MFPApp().samplerate != samplerate:
            log.debug(f"open_context: samplerate changing from {MFPApp().samplerate:d} to {samplerate:d}")
            MFPApp().samplerate = samplerate

        if DSPContext.create(node_id, context_id, ctxt_name):
            log.debug(f"open_context: created context, node={node_id} id={context_id} name={ctxt_name}")
            return True
        return False

    async def load_context(self, file_name, node_id, context_id):
        from .dsp_object import DSPContext
        from .mfp_app import MFPApp
        log.debug(f"load_context: loading {file_name} in context node={node_id} ctxt_id={context_id}")
        ctxt = DSPContext.lookup(node_id, context_id)
        patch = await MFPApp().open_file(file_name, ctxt, False)
        patch.hot_inlets = list(range(len(patch.inlets)))
        patch.dsp_embed = True
        patch.gui_params['deletable'] = False
        return patch.obj_id

    async def close_context(self, node_id, context_id):
        from .dsp_object import DSPContext
        from .mfp_app import MFPApp
        ctxt = DSPContext.lookup(node_id, context_id)

        to_delete = []
        for _, patch in MFPApp().patches.items():
            if patch.context == ctxt:
                to_delete.append(patch)

        for patch in to_delete:
            pid = patch.obj_id
            await patch.delete()
            if pid in MFPApp().patches:
                del MFPApp().patches[pid]

        if not len(MFPApp().patches):
            await MFPApp().finish_soon()
            return None

    async def freewheel(self, patch_id, num_frames):
        from .dsp_object import DSPObject
        from .mfp_app import MFPApp
        patch = MFPApp().recall(patch_id)
        dsp_factory = await MFPApp().rpc_host.require(
            DSPObject, host_id=patch.context.node_id
        )
        context_id = patch.context.context_id
        await dsp_factory.freewheel(patch_id, context_id, num_frames)

    async def dsp_load(self, patch_id):
        from .dsp_object import DSPObject
        from .mfp_app import MFPApp
        patch = MFPApp().recall(patch_id)
        if not patch or not MFPApp().rpc_host:
            return 0

        dsp_factory = await MFPApp().rpc_host.require(
            DSPObject, host_id=patch.context.node_id
        )
        context_id = patch.context.context_id
        return await dsp_factory.dsp_load(patch_id, context_id)

    def open_patches(self):
        from .mfp_app import MFPApp
        return [p.obj_id for p in MFPApp().patches.values()]

    async def has_unsaved_changes(self, obj_id):
        from .mfp_app import MFPApp
        patch = MFPApp().recall(obj_id)

        if patch is None:
            return False
        return await patch.has_unsaved_changes()

    def resolve(self, name, patch_id, scope=None):
        from .mfp_app import MFPApp
        patch = MFPApp().recall(patch_id)
        obj = patch.resolve(name, scope)
        if obj is not Unbound:
            return obj.obj_id
        return obj

    @noresp
    def quit(self):
        from .mfp_app import MFPApp
        MFPApp().async_task(MFPApp().finish())

    def toggle_pause(self):
        from .mfp_app import MFPApp
        return MFPApp().toggle_pause()
