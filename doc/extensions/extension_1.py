
from mfp.mfp_app import MFPApp
from mfp.processor import Processor


class Extension1 (Processor):
    def __init__(self, init_type, init_args, patch, scope, name):
        Processor.__init__(self, 1, 0, init_type, init_args, patch, scope, name)
        self.dsp_inlets = [0]
        self.dsp_outlets = [0] 

    async def setup(self):
        await self.dsp_init("ext1~")

    def trigger(self):
        pass 

MFPApp().register("ext1~", Extension1)
