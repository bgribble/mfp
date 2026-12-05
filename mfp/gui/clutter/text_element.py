"""
clutter/text_element.py -- clutter backend for text (comment) elements

Copyright (c) Bill Gribble <grib@billgribble.com>
"""

from gi.repository import Clutter
import cairo

from mfp.utils import catchall
from ..colordb import ColorDB
from .base_element import ClutterBaseElementImpl
from ..text_element import (
    TextElement,
    TextElementImpl
)


class ClutterTextElementImpl(TextElementImpl, ClutterBaseElementImpl, TextElement):
    backend_name = "clutter"

    def __init__(self, window, x, y, **kwargs):
        super().__init__(window, x, y, **kwargs)

        self.texture = Clutter.Canvas.new()
        self.texture.connect("draw", self.draw_cb)
        self.group.set_content(self.texture)

        self.update_required = True
        self.width = 12
        self.height = 12
        self.texture.set_size(self.width, self.height)
        self.group.set_size(self.width, self.height)
        self.group.set_reactive(True)
        self.group.set_position(x, y)

    def redraw(self):
        self.texture.invalidate()
        self.draw_ports()

    @catchall
    def draw_cb(self, texture, ct, width, height):
        # clear the drawing area
        ct.save()
        ct.set_operator(cairo.OPERATOR_CLEAR)
        ct.paint()
        ct.restore()

        # fill to paint the background
        color = ColorDB().normalize(self.get_color('fill-color'))
        ct.set_source_rgba(color.red, color.green, color.blue, color.alpha)
        ct.rectangle(0, 0, width, height)
        ct.fill()

        if self.clickchange or self.get_style('border'):
            ct.set_line_width(1.0)
            ct.translate(0.5, 0.5)
            ct.set_antialias(cairo.ANTIALIAS_NONE)
            ct.rectangle(0, 0, width-1, height-1)
            color = ColorDB().normalize(self.get_color('stroke-color'))
            ct.set_source_rgba(color.red, color.green, color.blue, color.alpha)
            ct.stroke()
        return True

    async def update(self):
        await super().update()
        await self.set_size(
            self.label.get_width() + 2*self.ELBOW_ROOM,
            self.label.get_height() + self.ELBOW_ROOM
        )
        self.redraw()
        self.draw_ports()

    async def set_size(self, width, height, **kwargs):
        await super().set_size(width, height, **kwargs)

        self.texture.set_size(width, height)
        self.texture.invalidate()
