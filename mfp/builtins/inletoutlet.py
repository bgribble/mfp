'''
p_inletoutlet.py: inlet and outlet processors for patches

Copyright (c) 2010 Bill Gribble <grib@billgribble.com>
'''

from mfp import log
from mfp.gui.param_info import ParamInfo

from .. import Uninit
from ..mfp_app import MFPApp
from ..processor import AsyncOutput, Processor


class Inlet(Processor):
    doc_tooltip_obj = "Message input to patch"
    doc_tooltip_cold = "Message input to patch"
    doc_tooltip_hot = "Message input to patch (hot)"

    do_onload = False
    property_defs = {
        'lv2_description': ParamInfo(label="Description", param_type=str, show=True),
        'lv2_type': ParamInfo(
            label="(lv2) Port type",
            choices=[('MIDI', 'midi'), ('Control', 'control')],
            param_type=str, show=True
        ),
        'lv2_default_val': ParamInfo(label="(lv2) Default value [control ports]", param_type=float, show=True),
        'lv2_minimum_val': ParamInfo(label="(lv2) Minimum value [control ports]", param_type=float, show=True),
        'lv2_maximum_val': ParamInfo(label="(lv2) Maximum value [control ports]", param_type=float, show=True),
    }

    def __init__(self, init_type, init_args, patch, scope, name, defs=None):
        extra=defs or {}
        if patch:
            initargs, kwargs = patch.parse_args(init_args, **extra)
        else:
            initargs = []

        if len(initargs):
            self.inletnum = initargs[0]
        elif patch is not None:
            self.inletnum = len(patch.inlet_objects)
            init_args = str(self.inletnum)
        else:
            self.inletnum = 0
            init_args = "0"

        Processor.__init__(self, 1, 1, init_type, init_args, patch, scope, name, defs)
        if self.inletnum in patch.hot_inlets:
            self.doc_tooltip_obj = self.doc_tooltip_hot
        else:
            self.doc_tooltip_obj = self.doc_tooltip_cold

        self.properties = {
            "lv2_type": extra.get("lv2_type", "control"),
            "lv2_description": "Control input",
            "lv2_default_val": 0,
            "lv2_minimum_val": 0,
            "lv2_maximum_val": 1.0
        }

    async def clone(self, patch, scope, name):
        # for inlet and outlet, always clear initargs so an xlet number is
        # selected automatically
        prms = self.save()
        if self.inletnum in patch.hot_inlets:
            hot = True
        else:
            hot = False

        newobj = await MFPApp().create(prms.get("type"), None, patch, scope, name)
        newobj.load(prms)
        if hot:
            newobj.hot()
        return newobj

    def hot(self):
        if self.inletnum not in self.patch.hot_inlets:
            self.patch.hot_inlets.append(self.inletnum)
            self.doc_tooltip_obj = self.doc_tooltip_hot

    def cold(self):
        if self.inletnum in self.patch.hot_inlets:
            self.patch.hot_inlets.remove(self.inletnum)
            self.doc_tooltip_obj = self.doc_tooltip_cold

    async def trigger(self):
        self.outlets[0] = self.inlets[0]
        self.inlets[0] = Uninit


class SignalInlet(Inlet):
    doc_tooltip_obj = "Signal input to patch"

    property_defs = {
        'lv2_description': ParamInfo(label="Description", param_type=str, show=True),
    }
    def __init__(self, init_type, init_args, patch, scope, name, defs=None):
        Inlet.__init__(self, init_type, init_args, patch, scope, name, defs)
        self.dsp_outlets = [0]
        self.dsp_inlets = [0]
        self.properties = {
            "lv2_description": "Signal inlet"
        }

    async def setup(self, **kwargs):
        await self.dsp_init("inlet~", io_channel=self.inletnum)


class Outlet(Processor):
    doc_tooltip_obj = "Message output from patch"
    do_onload = False
    clear_outlets = False

    property_defs = {
        'lv2_description': ParamInfo(label="Description", param_type=str, show=True),
        'lv2_type': ParamInfo(
            label="(lv2) Port type",
            choices=[('MIDI', 'midi'), ('Control', 'control')],
            param_type=str, show=True
        ),
    }

    def __init__(self, init_type, init_args, patch, scope, name, defs=None):
        extra=defs or {}
        if patch:
            initargs, kwargs = patch.parse_args(init_args, **extra)
        else:
            initargs = []

        if len(initargs):
            self.outletnum = initargs[0]
        elif patch is not None:
            self.outletnum = len(patch.outlet_objects)
            init_args = str(self.outletnum)
        else:
            self.outletnum = 0
            init_args = "0"

        Processor.__init__(self, 1, 1, init_type, init_args, patch, scope, name, defs)
        self.properties = {
            "lv2_type": extra.get("lv2_type", "control"),
            "lv2_description": "Control outlet",
        }

    async def clone(self, patch, scope, name):
        # for inlet and outlet, always clear initargs so an xlet number is
        # selected automatically

        prms = self.save()
        newobj = await MFPApp().create(prms.get("type"), None, patch, scope, name)
        newobj.load(prms)
        return newobj

    async def trigger(self):
        in_value = self.inlets[0]
        self.inlets[0] = Uninit

        self.add_output(0, in_value)


class SignalOutlet(Outlet):
    doc_tooltip_obj = "Signal output from patch"

    property_defs = {
        'lv2_description': ParamInfo(label="Description", param_type=str, show=True),
    }

    def __init__(self, init_type, init_args, patch, scope, name, defs=None):
        Outlet.__init__(self, init_type, init_args, patch, scope, name, defs)
        self.dsp_outlets = [0]
        self.dsp_inlets = [0]
        self.properties = {
            "lv2_description": "Signal outlet"
        }

    async def setup(self, **kwargs):
        await self.dsp_init("outlet~", io_channel=self.outletnum)


def register():
    MFPApp().register("inlet", Inlet)
    MFPApp().register("outlet", Outlet)
    MFPApp().register("inlet~", SignalInlet)
    MFPApp().register("outlet~", SignalOutlet)
