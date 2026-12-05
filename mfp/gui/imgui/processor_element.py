"""
imgui/processor_element.py -- imgui backend for processor elements

Copyright (c) Bill Gribble <grib@billgribble.com>
"""

from mfp import log
from flopsy import mutates
from mfp.gui.colordb import ColorDB
from imgui_bundle import imgui, imgui_node_editor as nedit, ImVec4
from .base_element import ImguiBaseElementImpl
from ..processor_element import (
    ProcessorElement,
    ProcessorElementImpl,
)


class ImguiProcessorElementImpl(ProcessorElementImpl, ImguiBaseElementImpl, ProcessorElement):
    backend_name = "imgui"

    style_defaults = {
        'padding': dict(left=4, top=2, right=4, bottom=2)
    }

    def __init__(self, window, x, y, **kwargs):
        super().__init__(window, x, y, **kwargs)
        self.node_id = None
        self.min_width = self.width = 20
        self.min_height = self.height = 21
        self.position_set = False

    def update_export_size(self):
        min_x = None
        max_x = None
        min_y = None
        max_y = None
        for c in self.children:
            child_max_x = (
                c.position_x + c.width
            )
            child_max_y = (
                c.position_y + c.height
            )
            min_x = min(min_x, c.position_x) if min_x is not None else c.position_x
            max_x = max(max_x, child_max_x) if max_x is not None else child_max_x
            min_y = min(min_y, c.position_y) if min_y is not None else c.position_y
            max_y = max(max_y, child_max_y) if max_y is not None else child_max_y

        if min_x is not None and max_x is not None:
            export_w = max_x - min_x
            self.export_w = export_w
        if min_y is not None and max_y is not None:
            export_h = max_y - min_y
            self.export_h = export_h

    @mutates('position_x', 'position_y', 'width', 'height', 'export_w', 'export_h', undoable=False)
    def render(self):
        """
        processor element

        * rectangle with hard corners
        * top and bottom "rails" containing ports
        * semicircular ports
        """
        # style
        padding = self.get_style('padding')
        padding_tpl = (
            padding.get('left', 0),
            padding.get('top', 0),
            padding.get('right', 0),
            padding.get('bottom', 0)
        )
        nedit.push_style_var(nedit.StyleVar.node_rounding, 0.25)
        nedit.push_style_var(nedit.StyleVar.node_padding, ImVec4(*padding_tpl))
        nedit.push_style_var(nedit.StyleVar.node_border_width, 1.25)

        nedit.push_style_color(
            nedit.StyleColor.node_bg,
            self.get_color('fill-color').to_rgbaf()
        )
        nedit.push_style_color(
            nedit.StyleColor.node_border,
            self.get_color('stroke-color').to_rgbaf()
        )
        imgui.push_style_var(imgui.StyleVar_.item_spacing, (0.0, 0.0))

        ##########################
        # render
        if self.node_id is None:
            self.node_id = nedit.NodeId.create()
            self.position_set = False
            nedit.set_node_position(
                self.node_id,
                (self.position_x, self.position_y)
            )
            nedit.set_node_z_position(self.node_id, self.position_z)

        self.render_sync_with_imgui()

        nedit.begin_node(self.node_id)

        # node content: just the label
        imgui.begin_group()
        label_w = 0
        label_h = 0
        label_space = 0
        if self.show_label or not self.children:
            self.label.render(highlight=self.highlight_text)
            label_w, label_h = imgui.get_item_rect_size()
            label_space = label_h + 4
        else:
            imgui.dummy([1, 1])
            label_w = 1
            label_h = 1
            label_space = 1

        port_alloc_w = self.port_alloc()

        if self.export_w is not None:
            min_w = max(self.min_width, self.export_w)
        else:
            min_w = self.min_width
            min_w = max(min_w, port_alloc_w)

        if self.export_h is not None:
            min_h = max(self.min_height, self.export_h + label_space)
        else:
            min_h = self.min_height

        if label_w < min_w:
            imgui.same_line()
            imgui.dummy([min_w - label_w, 1])
        if (label_h + 4) <= min_h:
            imgui.dummy([1, min_h - (label_space - 2)])
            if self.children:
                # if there will be children here, color it like the canvas
                dl = imgui.get_window_draw_list()
                child_start = imgui.get_item_rect_min()
                child_end = imgui.get_item_rect_max()
                vspace = 0
                if label_h > 1:
                    vspace = 2
                dl.add_rect_filled(
                    [child_start[0] - 2, child_start[1] + vspace],
                    [child_end[0] + max(min_w, label_w) + 1, child_end[1]],
                    ColorDB().backend.im_col32(self.get_color("canvas-color"))
                )
        imgui.end_group()

        # connections
        self.render_ports()

        # status badge
        self.render_badge()

        nedit.end_node()

        # update size and position after render
        p_tl = imgui.get_item_rect_min()
        p_br = imgui.get_item_rect_max()

        self.width = p_br[0] - p_tl[0]
        self.height = p_br[1] - p_tl[1]

        self.render_sync_position(p_tl[0], p_tl[1])

        if self.export_w is not None:
            self.update_export_size()
        # render
        ##########################

        imgui.pop_style_var()
        nedit.pop_style_color(2)  # color
        nedit.pop_style_var(3)  # padding, rounding

    def draw_ports(self):
        super().draw_ports()

    @mutates('position_x', 'position_y')
    async def move(self, x, y, **kwargs):
        await super().move(x, y, **kwargs)

    async def delete(self, **kwargs):
        await super().delete(**kwargs)

    def redraw(self):
        super().redraw()

    async def label_changed_cb(self, *args):
        pass

    @mutates('width', 'height')
    async def set_size(self, width, height, **kwargs):
        await super().set_size(width, height, **kwargs)
