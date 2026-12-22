import inspect
import io

from ..bang import Uninit
from ..mfp_app import MFPApp
from ..processor import Processor


class EOF:
    pass


class FileName(Processor):
    doc_tooltip_obj = "Prompt for a filename"
    doc_tooltip_inlet = ["Prompt or bang to trigger"]
    doc_tooltip_outlet = ["Filename output"]

    def __init__(self, init_type, init_args, patch, scope, name, defs=None):
        self.filename = None
        self.prompt = "Filename:"
        self.mode = "open"

        Processor.__init__(self, 1, 1, init_type, init_args, patch, scope, name, defs)
        extra=defs or {}
        initargs, kwargs = self.parse_args(init_args, **extra)

    async def _await_response(self):
        self.filename = await MFPApp().gui_command.cmd_get_input(
            self.prompt, default=self.filename, filename=self.mode
        )
        await self.send(self.filename)

    async def trigger(self):
        if isinstance(self.inlets[0], str):
            self.filename = self.inlets[0]
            self.outlets[0] = self.filename
        elif MFPApp().gui_command:
            MFPApp().async_task(self._await_response())
        else:
            self.outlets[0] = self.filename


class FileIO(Processor):
    doc_tooltip_obj = "File I/O processor"
    doc_tooltip_inlet = ["Message data or method call input"]
    doc_tooltip_outlet = ["File data output"]

    def __init__(self, init_type, init_args, patch, scope, name, defs=None):
        self.filename = None
        self.fileobj = None
        self.mode = "r"
        self.need_close = True

        Processor.__init__(self, 1, 1, init_type, init_args, patch, scope, name, defs)
        extra=defs or {}
        initargs, kwargs = self.parse_args(init_args, **extra)

        if len(initargs) > 1:
            self.mode = initargs[1]
        if len(initargs) > 0:
            if isinstance(initargs[0], io.IOBase):
                self.fileobj = initargs[0]
                self.filename = self.fileobj.name
                self.mode = self.fileobj.mode
                self.need_close = False
            else:
                self.filename = initargs[0]
                self.open()

    async def trigger(self):
        self.fileobj.write(self.inlets[0])
        self.inlets[0] = Uninit

    async def method(self, message, inlet):
        rv = message.call(self)
        if inspect.isawaitable(rv):
            rv = await rv
        self.inlets[inlet] = Uninit
        self.outlets[0] = rv

    def read(self, size=None):
        if size is None:
            rv = self.fileobj.read()
        else:
            rv = self.fileobj.read(size)
        if rv == '':
            return EOF()
        return rv

    def rewind(self):
        if self.fileobj:
            self.fileobj.seek(0)

    def readline(self):
        rv = self.fileobj.readline()
        if rv == '':
            return EOF()
        return rv

    def readlines(self):
        return self.fileobj.readlines()

    def use(self, fileobj):
        self.fileobj = fileobj
        self.filename = fileobj.name
        self.mode = fileobj.mode

    def open(self, filename=None, mode=None):
        if filename is not None:
            self.filename = filename
        if mode is not None:
            self.mode = mode
        if self.filename is not None:
            if self.fileobj and self.need_close:
                self.close()
            self.fileobj = open(self.filename, self.mode)
            self.need_close = True

    def close(self):
        if self.fileobj:
            self.fileobj.close()
            self.fileobj = None



def register():
    MFPApp().register("file", FileIO)
    MFPApp().register("filename", FileName)
