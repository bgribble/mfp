#! /usr/bin/env python
'''
arith.py:  Builtin arithmetic DSP ops

Copyright (c) Bill Gribble <grib@billgribble.com>
'''

from mfp.processor import Processor

from ..mfp_app import MFPApp


class ArithProcessor(Processor):
    doc_tooltip_obj = "Signal arithmetic"
    doc_tooltip_inlet = ["Input signal", "Input signal (default: initarg 0)"]
    doc_tooltip_outlet = ["Output signal"]

    def __init__(self, init_type, init_args, patch, scope, name, defs=None):
        op_type = init_type

        if init_type[0] == '{' and init_type[-1] == '}':
            op_type = patch.parse_obj(init_type[1:-1])

        self.arith_op = op_type

        Processor.__init__(self, 2, 1, init_type, init_args, patch, scope, name, defs)

        self.init_const = 0.0
        extra=defs or {}
        initargs, kwargs = self.parse_args(init_args, **extra)
        if len(initargs):
            self.init_const = initargs[0]

        self.dsp_inlets = [0, 1]
        self.dsp_outlets = [0]

    async def setup(self, **kwargs):
        await self.dsp_init(self.arith_op, _sig_1=self.init_const)

    async def trigger(self):
        pass


class ArithAdd(ArithProcessor):
    doc_tooltip_obj = "Add signals"


class ArithSub(ArithProcessor):
    doc_tooltip_obj = "Subtract signals"


class ArithMul(ArithProcessor):
    doc_tooltip_obj = "Multiply signals"


class ArithDiv(ArithProcessor):
    doc_tooltip_obj = "Divide signals"


class ArithLt(ArithProcessor):
    doc_tooltip_obj = "Compare signals"
    doc_tooltip_outlet = ["Output signal (boolean)"]


class ArithGt (ArithProcessor):
    doc_tooltip_obj = "Compare signals"
    doc_tooltip_outlet = ["Output signal (boolean)"]


def register():
    MFPApp().register("+~", ArithAdd)
    MFPApp().register("-~", ArithSub)
    MFPApp().register("*~", ArithMul)
    MFPApp().register("/~", ArithDiv)
    MFPApp().register(">~", ArithGt)
    MFPApp().register("<~", ArithLt)
