"""
connection_element.py -- connection between elements

Copyright (c) Bill Gribble <grib@billgribble.com>
"""

from flopsy import mutates, saga
from abc import ABCMeta, abstractmethod
from mfp import log
from mfp.gui_main import MFPGUI

from .modes.connection import ConnectionMode
from .backend_interfaces import BackendInterface
from .base_element import BaseElement, ParamInfo


class ConnectionElementImpl(BackendInterface, metaclass=ABCMeta):
    @abstractmethod
    def redraw(self):
        pass


class ConnectionElement(BaseElement):
    display_type = "connection"
    store_type = "ConnectionElement"

    LINE_WIDTH = 1.5

    # FIXME object state elements should be object types
    store_attrs = {
        **BaseElement.store_attrs,
        "rotation": ParamInfo(label="Rotation", param_type=float),
        "dashed": ParamInfo(label="Dashed", param_type=bool),
        "obj_1": ParamInfo(label="From object", param_type=int),
        "port_1": ParamInfo(label="From port", param_type=int),
        "obj_2": ParamInfo(label="To object", param_type=int),
        "port_2": ParamInfo(label="To port", param_type=int),
        "snoop": ParamInfo(label="Snoop messages", param_type=bool),
    }

    def __init__(self, window, position_x, position_y, **kwargs):
        self.obj_1 = None
        self.port_1 = None
        self.obj_2 = None
        self.port_2 = None
        self.width = None
        self.height = None
        self.rotation = 0.0
        self.dashed = False
        self.dsp_connect = False
        self.snoop = False

        super().__init__(window, position_x, position_y, **kwargs)

    @classmethod
    def get_backend(cls, backend_name):
        return ConnectionElementImpl.get_backend(backend_name)

    @classmethod
    def build(cls, window, *args, **kwargs):
        obj_1 = kwargs.get("obj_1")
        port_1 = kwargs.get("port_1")
        obj_2 = kwargs.get("obj_2")
        port_2 = kwargs.get("port_2")
        dashed = kwargs.get("dashed", False)

        backend = cls.get_backend(MFPGUI().backend_name)
        px, py = obj_1.get_position()

        connection = backend(window, px, py)
        connection.connect(obj_1, port_1, obj_2, port_2, dashed)

        return connection

    @mutates("obj_1", "obj_2", "port_1", "port_2", "dashed", "position_z")
    def connect(self, obj_1, port_1, obj_2, port_2, dashed=False):
        self.obj_1 = obj_1
        self.port_1 = port_1
        self.obj_2 = obj_2
        self.port_2 = port_2
        self.dashed = dashed

        if obj_1.layer and obj_1.layer != self.layer:
            self.move_to_layer(obj_1.layer)

        self.position_z = self.obj_1.position_z

        if port_1 in obj_1.dsp_outlets:
            self.dsp_connect = True
        self.redraw()

    @saga("dashed")
    async def reenable_connection(self, action, state_diff, previous):
        """
        SET_DASHED (False) is dispatched when we commit a connection
        to reverse that we need to recreate the input mode
        """
        if action.type_name != "RESTORE_STATE":
            return

        trigger = action.payload.get("trigger").type_name

        if trigger != "UNDO" or "dashed" not in state_diff:
            yield None

        if state_diff.get("dashed")[0] is False and self.dashed:
            m = ConnectionMode(self.app_window, self.obj_1)
            m.source_port = self.port_1
            m.dest_obj = self.obj_2
            m.dest_port = self.port_2
            m.connection = self
            self.app_window.input_mgr.enable_minor_mode(m)

    async def delete(self, delete_obj=True, **kwargs):
        await super().delete(**kwargs)
        if (
            delete_obj
            and not self.dashed
            and self.obj_1
            and self.obj_2
            and self.obj_1.obj_id is not None
            and self.obj_2.obj_id is not None
        ):
            await MFPGUI().mfp.disconnect(
                self.obj_1.obj_id, self.port_1, self.obj_2.obj_id, self.port_2
            )
        if self.obj_1 and self in self.obj_1.connections_out:
            self.obj_1.connections_out.remove(self)
        if self.obj_2 and self in self.obj_2.connections_in:
            self.obj_2.connections_in.remove(self)

        self.obj_1 = None
        self.obj_2 = None

    def corners(self):
        if self.obj_1 and self.obj_2:
            p1 = self.obj_1.port_center(BaseElement.PORT_OUT, self.port_1)
            p2 = self.obj_2.port_center(BaseElement.PORT_IN, self.port_2)
            return [p1, p2]
        return None
