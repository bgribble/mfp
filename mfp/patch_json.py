#! /usr/bin/env python
'''
patch_json.py
Methods to save and load JSON patch data

Copyright (c) 2012 Bill Gribble <grib@billgribble.com>
'''

import simplejson as json

from . import log
from .patch import Patch
from .utils import extends


def _dumb_load(ctor, values):
    # try a couple of strategies
    try:
        initobj = ctor()
        for attr, value in values.items():
            setattr(initobj, attr, value)
        return initobj
    except Exception:
        pass

    try:
        initobj = ctor(**values)
        return initobj
    except Exception:
        pass

    return None


def ext_encode(klass):
    ExtendedEncoder.DICTTYPES['__' + klass.__name__ + '__'] = klass
    return klass


class ExtendedEncoder (json.JSONEncoder):
    from datetime import date, datetime

    from .bang import BangType, UninitType
    from .buffer_info import BufferInfo
    from .evaluator import LazyExpr
    from .gui.colordb import RGBAColor
    from .gui.ticks import ScaleType
    from .method import MethodCall

    DICTTYPES = {
        '__BangType__': BangType,
        '__BufferInfo__': BufferInfo,
        '__MethodCall__': MethodCall,
        '__RGBAColor__': RGBAColor,
        '__UninitType__': UninitType,
    }

    ATTRTYPES = {
        "__datetime__": (
            datetime,
            ("year", "month", "day", "hour", "minute", "second", "microsecond", "tzinfo")
        ),
        "__date__": (
            date,
            ("year", "month", "day")
        ),
        '__LazyExpr__': (
            LazyExpr,
            ("text",)
        ),
    }

    DUMBTYPES = (ScaleType,)

    def default(self, obj):
        if isinstance(obj, tuple([t[0] for t in ExtendedEncoder.ATTRTYPES.values()])):
            key = f"__{obj.__class__.__name__}__"
            attrs = ExtendedEncoder.ATTRTYPES.get(key)[1]
            return {key: {a: getattr(obj, a) for a in attrs}}
        elif isinstance(obj, tuple(ExtendedEncoder.DICTTYPES.values())):
            key = f"__{obj.__class__.__name__}__"
            return {key: obj.__dict__}
        elif isinstance(obj, self.DUMBTYPES):
            return str(obj)
        else:
            return json.JSONEncoder.default(self, obj)


def extended_decoder_hook(saved):
    from .bang import Bang, Uninit
    if (isinstance(saved, dict) and len(saved.keys()) == 1):
        tname, tdict = list(saved.items())[0]
        if tname == "__BangType__":
            return Bang
        elif tname == "__UninitType__":
            return Uninit
        elif tname in ExtendedEncoder.DICTTYPES:
            ctor = ExtendedEncoder.DICTTYPES.get(tname)
            if ctor:
                if hasattr(ctor, 'load'):
                    loaded = ctor.load(tdict)
                    return loaded
                else:
                    return _dumb_load(ctor, tdict)
        elif tname in ExtendedEncoder.ATTRTYPES:
            tinfo = ExtendedEncoder.ATTRTYPES.get(tname)
            if tinfo:
                ctor = tinfo[0]
                loaded = ctor(**tdict)
                return loaded
    return saved


@extends(Patch)
async def json_deserialize(self, json_data):
    from .scope import NaiveScope

    f = json.loads(json_data, object_hook=extended_decoder_hook)
    self.init_type = f.get('type')

    # don't swap Patch gui_params if this isn't a top-level patch
    if self.patch is None:
        self.gui_params = f.get('gui_params', {})
        self.gui_params['top_level'] = True
    else:
        # pick out a few things that we need
        gp = f.get('gui_params', {})
        for prm in (
            'num_inlets', 'num_outlets', 'export_x', 'export_y', 'export_w',
            'export_h', 'panel_mode'
        ):
            if prm in gp:
                self.gui_params[prm] = gp[prm]
        self.gui_params['top_level'] = False

    # reset params that need it
    self.gui_params["obj_id"] = self.obj_id
    self.gui_params["name"] = self.name

    # clear old objects
    for o in self.objects.values():
        await o.delete()
    self.objects = {}
    self.scopes = {}
    self.inlet_objects = []
    self.doc_tooltip_inlet = []
    self.outlet_objects = []
    self.doc_tooltip_outlet = []
    self.dispatch_objects = []
    self.presets = f.get("presets", {})

    # create new objects
    # dumb_scope will allow multiple objects with a name, we will resolve when
    # reloading scopes
    dumb_scope = NaiveScope()
    idmap = await self.json_unpack_objects(f, dumb_scope)

    # load new scopes
    scopes = f.get("scopes", {})
    for scopename, bindings in scopes.items():
        s = self.add_scope(scopename)
        for name, oid in bindings.items():
            if name in ("self", "patch"):
                continue

            obj = idmap.get(oid)
            if obj is None:
                continue
            else:
                dumb_scope.unbind(obj.name)
                self.bind(name, s, obj)
                obj.scope = s
                obj.gui_params['scope'] = obj.scope.name

    self.default_scope = self.scopes.get('__patch__') or self.add_scope("__patch__")
    self.init_bindings()

    # failsafe -- add un-scoped objects to default scope
    for oid, obj in self.objects.items():
        if obj.scope is dumb_scope:
            dumb_scope.unbind(obj.name)
            self.bind(obj.name, self.default_scope, obj)
            obj.scope = self.default_scope

    # make connections
    await self.json_unpack_connections(f, idmap)

    inlets = len(self.inlet_objects)
    if not inlets:
        inlets = 1
    self.resize(inlets, len(self.outlet_objects))

    hot = f.get('hot_inlets')
    if hot is not None:
        self.hot_inlets = hot

    for oid, obj in self.objects.items():
        await obj.onload(-1)


@extends(Patch)
async def json_unpack_connections(self, data, idmap, await_gui=False):
    for oid, prms in data.get('objects', {}).items():
        oid = int(oid)
        conn = prms.get("connections", [])
        srcobj = idmap.get(oid)
        if srcobj is None:
            continue
        for outlet in range(0, len(conn)):
            connlist = conn[outlet]
            for c in connlist:
                dstobj = idmap.get(c[0])
                inlet = c[1]
                if dstobj is not None:
                    await srcobj.connect(
                        outlet, dstobj, inlet, await_gui=await_gui
                    )


@extends(Patch)
async def json_unpack_objects(self, data, scope):
    from .mfp_app import MFPApp
    idmap = {}
    idlist = list(data.get('objects').keys())
    idlist.sort(key=lambda x: int(x))
    need_gui = []

    skipped_objects = 0

    for oid in idlist:
        prms = data.get('objects')[oid]

        if not prms:
            skipped_objects += 1
            error = f"No parameters for object '{oid}'"
            self.error(error)
            continue

        otype = prms.get('type')
        oargs = prms.get('initargs')
        oname = prms.get('name')

        newobj = await MFPApp().create(
            otype, oargs, self, scope, oname, params=prms.get('gui_params'), setup=False
        )
        if not newobj:
            skipped_objects += 1
            error = f"Could not create element '{otype}' with args '{oargs}'"
            self.error(error)
            continue

        if newobj.count_errors:
            self.error(f"Error while creating element '{otype}' with args '{oargs}'")

        newobj.patch = self
        newobj.load(prms)
        if self.gui_created:
            need_gui.append(newobj)
        await newobj.setup(params=prms.get('gui_params'))

        idmap[int(oid)] = newobj

    # find mapping for self to catch vias
    defscope = data.get('scopes').get('__patch__')
    selfid = int(defscope.get("self") or "0")
    idmap[selfid] = self

    self.update_export_bounds()
    for obj in need_gui:
        await obj.create_gui()

    if skipped_objects:
        log.debug(f"[{self.init_type}] Could not create {skipped_objects} component objects. Check your search path (-p option)")
    return idmap


@extends(Patch)
async def json_serialize(self):
    from .mfp_app import MFPApp
    from .processor import Processor
    f = {}
    f['type'] = self.init_type
    gprms = {
        k: v for k, v in self.gui_params.items()
        if k not in ['dsp_context']
    }
    gprms['name'] = self.init_type
    f['gui_params'] = gprms
    f['hot_inlets'] = self.hot_inlets
    f['presets'] = self.presets

    allobj = {}
    keys = list(self.objects.keys())
    keys.sort()
    for oid in keys:
        o = self.objects.get(oid)
        if not o:
            continue
        if (
            isinstance(o, MFPApp)
            or not o.save_to_patch
            or not o.status == Processor.READY
        ):
            continue
        oinfo = o.save()
        allobj[oid] = oinfo

    f['objects'] = allobj

    scopes = {}
    for scopename, scope in self.scopes.items():
        bindings = {}
        for objname, obj in scope.bindings.items():
            if not obj:
                log.warning("json_serialize: name", objname, "has no bound object")
                continue
            if (
                isinstance(obj, MFPApp)
                or not obj.save_to_patch
                or not obj.status == Processor.READY
            ):
                continue
            bindings[objname] = obj.obj_id

        scopes[scopename] = bindings

    f['scopes'] = scopes
    return json.dumps(f, sort_keys=True, indent=4, cls=ExtendedEncoder)
