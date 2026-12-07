"""
imgui/text_widget.py -- backend implementation of TextWidget for Imgui
"""

import re
from imgui_bundle import imgui
from imgui_bundle import imgui_node_editor as nedit
from imgui_bundle import imgui_md as markdown

from mfp import log
from mfp.gui_main import MFPGUI
from mfp.gui.colordb import ColorDB
from ..text_widget import TextWidget, TextWidgetImpl

# FIXME -- config
default_tt_font_name = "Inconsolata"
default_tt_font_size = 18
default_prop_font_name = "Roboto"
default_prop_font_size = 14


# parse the get_debug_name() output to get shape and size info
def _font_info(info):
    family = None
    shape = None
    size = None

    parts = info.split(" ")
    if len(parts) > 1:
        try:
            size = float(re.sub("[^0-9]", "", parts[-1]))
            parts = parts[:-1]
        except Exception:
            pass

    parts = " ".join(parts).split("-")
    if len(parts) > 1:
        shape = parts[-1].lower()
        parts = parts[:-1]

    family = "-".join(parts)
    return family, shape, size


def _font_key(f):
    font_shapes = dict(
        regular="regular",
        medium="regular",
        bold="bold",
        italic="italic",
        regularitalic="italic",
        bolditalic="bolditalic",
    )
    family, shape, _ = _font_info(f.get_debug_name())
    shape_name = font_shapes.get(shape, "regular")
    fkey = f"{family or 'unnamed'}__{shape_name}"
    return fkey


class ImguiTextWidgetImpl(TextWidget, TextWidgetImpl):
    backend_name = "imgui"
    blink_cursor = False

    block_cursor_alpha = 0x60

    imgui_currently_rendering = None
    imgui_font_atlas = {}
    imgui_font_current = None

    def __init__(self, container):
        super().__init__()
        self.container = container
        self.parent = None
        self.text = ""
        self.markdown_text = ""
        self.wrapped_text = ""
        self.width = 0
        self.height = 0
        self.position_x = 0
        self.position_y = 0
        self.position_set = False
        self.font_width = 6
        self.font_height = 11
        self.font_color = self.container.get_color("text-color")
        self.multiline = False

        self.selection_start = 0
        self.selection_end = 0

        self.cursor_pos = 0
        self.cursor_visible = False
        self.cursor_color = self.container.get_color(
            "text-cursor-color"
        ) or ColorDB().find("default-cursor-color")

        self.visible = True
        self.use_markup = False

        self.highlight_text = None
        self.highlight_color = self.container.get_color("text-color:match")

        self.font_key_stack = []
        self.color_stack_depth = 0
        self.font_stack_depth = 0
        # cached transformed text
        self.transform_in = None
        self.transform_out = None

    def set_editable(self, value):
        super().set_editable(value)
        if value:
            nedit.enable_shortcuts(False)
        else:
            nedit.enable_shortcuts(True)

    @classmethod
    def url_callback(cls, *args, **kwargs):
        pass

    @classmethod
    def image_callback(cls, filepath):
        from mfp.gui import image_utils

        texture_id, img_width, img_height = image_utils.load_texture_from_file(filepath)

        img = markdown.MarkdownImage()
        img.texture_id = texture_id
        img.col_border = (0, 0, 0, 0)
        img.col_tint = (1, 1, 1, 1)
        img.uv0 = (0, 0)
        img.uv1 = (1, 1)
        img.size = (img_width, img_height)

        return img

    @classmethod
    def markdown_div_callback(cls, div_class, is_opening_div):
        classes = div_class.split(" ")
        sizes = {
            "size-x-small": 8.0 / TextWidget.scale_factor,
            "size-small": 12.0 / TextWidget.scale_factor,
            "size-normal": 16.0 / TextWidget.scale_factor,
            "size-large": 20.0 / TextWidget.scale_factor,
            "size-x-large": 24.0 / TextWidget.scale_factor,
            "size-xx-large": 28.0 / TextWidget.scale_factor,
        }
        text_widget = cls.imgui_currently_rendering
        font_key_stack = cls.imgui_currently_rendering.font_key_stack
        if not font_key_stack:
            font_key_stack.append(
                (
                    _font_key(imgui.get_current_context().font),
                    imgui.get_current_context().font_size,
                )
            )

        font_key, font_size = list(f for f in font_key_stack if f)[-1]
        font_name, font_weight = font_key.split("__")

        font_size = font_size / TextWidget.scale_factor
        font_changed = False
        color = None

        # classes possible:
        # size-*, bold, italic, bolditalic, tt, color-rrggbbaa
        for c in classes:
            if c in sizes:
                font_size = sizes.get(c, font_size)
                font_changed = True

            if c in ["bold", "italic", "bolditalic", "regular"]:
                if c in ["regular", "bolditalic"]:
                    font_weight = c
                elif font_weight == "bold" and c == "italic":
                    font_weight = "bolditalic"
                elif font_weight == "italic" and c == "bold":
                    font_weight = "bolditalic"
                else:
                    font_weight = c
                font_changed = True

            if c == "tt":
                font_name = default_tt_font_name
                font_weight = "regular"
                font_changed = True

            if c == "prop":
                font_name = default_prop_font_name
                font_weight = "regular"
                font_changed = True

            if c.startswith("color"):
                colorparts = c.split("-")
                if len(colorparts) == 2:
                    hexcolor = colorparts[1]
                    r = int(hexcolor[0:2], 16) if len(hexcolor) >= 2 else 255
                    g = int(hexcolor[2:4], 16) if len(hexcolor) >= 4 else 255
                    b = int(hexcolor[4:6], 16) if len(hexcolor) >= 6 else 255
                    a = int(hexcolor[6:8], 16) if len(hexcolor) >= 8 else 255
                    color = imgui.IM_COL32(r, g, b, a)
            if c == "table":
                if is_opening_div:
                    imgui.push_style_var(imgui.StyleVar_.item_spacing, (12, 4))
                else:
                    imgui.pop_style_var()

        if is_opening_div:
            if font_changed:
                new_font_key = f"{font_name}__{font_weight}"
                new_font = cls.imgui_font_atlas.get(new_font_key, None)
                font_key_stack.append(
                    (
                        new_font_key if new_font else None,
                        font_size * TextWidget.scale_factor,
                    )
                )
                if new_font:
                    imgui.push_font(new_font, font_size)
                    cls.imgui_currently_rendering.font_stack_depth += 1
            if color:
                w = cls.imgui_currently_rendering
                imgui.push_style_color(imgui.Col_.text, color)
                cls.imgui_currently_rendering.color_stack_depth += 1
        else:
            if font_changed:
                old_font_key = font_key_stack[-1]
                font_key_stack[-1:] = []
                if old_font_key:
                    imgui.pop_font()
                    cls.imgui_currently_rendering.font_stack_depth -= 1
            if color:
                imgui.pop_style_color()
                cls.imgui_currently_rendering.color_stack_depth -= 1

    def simple_wrap(self, text, max_columns):
        lines = []
        line_words = []
        line_col = 0
        for line in text.split("\n"):
            if line == "":
                lines.append(line)
                continue
            for word_num, word in enumerate(line.split(" ")):
                if not word_num or (line_col + len(word) < max_columns):
                    line_words.append(word)
                    line_col += len(word) + 1

                    if line_col >= max_columns:
                        lines.append(" ".join(line_words))
                        line_col = 0
                        line_words = []
                else:
                    lines.append(" ".join(line_words))
                    line_col = len(word)
                    line_words = [word]

            if len(line_words) > 0:
                lines.append(" ".join(line_words))
                line_col = 0
                line_words = []

        return "\n".join(lines)

    def split_blocks(self, md_text):
        """
        we want to split out code blocks, since we don't do anything to
        their content

        code blocks are either ``` - delimited or start with exactly
        4 leading spaces and run until there are fewer than 4 leading
        spaces
        """
        match_pos = 0
        blocks = []
        for match in re.finditer(
            r"(^```(.*?)\n```)|(^    [^ ].*?\n(^    .*?\n)+)",
            md_text,
            re.MULTILINE | re.DOTALL,
        ):
            if match_pos < match.span()[0]:
                blocks.append((False, md_text[match_pos : match.span()[0]]))
            codeblock = match.group(0)
            blocks.append((True, codeblock))
            match_pos = match.span()[1]

        if match_pos != len(md_text):
            blocks.append((False, md_text[match_pos:]))

        return blocks

    def transform_codeblock(self, md_text):
        """
        code blocks are not working right now, so just change to a
        series of `escaped` lines
        """
        code_lines = []
        fenced = md_text.startswith("```")

        for line_num, line in enumerate(md_text.split("\n")):
            if fenced:
                if line_num == 0:
                    continue
                line = f"`{re.sub('```', '', line)}`"
            else:
                line = f"`{re.sub('^    ', '', line)}`"

            if line == "``":
                code_lines.append("")
            else:
                code_lines.append(line)

        if code_lines[-1] == "":
            code_lines = code_lines[:-1]

        return "\n<br>".join(code_lines)

    def transform_md(self, md_text):
        text_in = md_text

        # pango/html escape char replacements
        md_text = re.sub("&lt;", "<", md_text)
        md_text = re.sub("&gt;", ">", md_text)
        md_text = re.sub("&#([0-9]*);", lambda match: chr(int(match.group(1))), md_text)

        # exactly 4 spaces is a code block; 3 or 5 is a misguided blockquote
        md_text = re.sub(
            r"^   ([^ ]|  +)",
            lambda match: "> " + (match.group(1) if len(match.group(1)) == 1 else ""),
            md_text,
            flags=re.MULTILINE,
        )

        # add a newline before a block quote
        md_text = re.sub("^([^>][^\n]*?)\n(?=> )", "\\1\n", md_text, flags=re.MULTILINE)

        # single newlines with non-newline after are part of the
        # preceding paragraph, so replace newline with space -- unless it's
        # part of a table (starts with |) blockquote (>) or a list (starts with *)
        md_text = re.sub(
            "^([^>|*][^\n]*)\n(?=[^*>|\n])", r"\1 ", md_text, flags=re.MULTILINE
        )

        # remove spaces at start of blockquote lines
        md_text = re.sub("^> ", ">", md_text, flags=re.MULTILINE)

        # paragraphs (two newlines in a row) need a <br> to give them
        # appropriate visual spacing
        md_text = re.sub(
            "^([^>|*][^\n]*?)(?<!<br>)\n *\n",
            "\\1\n<br>\n\n",
            md_text,
            flags=re.MULTILINE,
        )
        md_text = re.sub(
            "^([^>|*][^\n]*?)(?<!<br>)\n *\n",
            "\\1\n<br>\n\n",
            md_text,
            flags=re.MULTILINE,
        )

        # linebreak after last line of block quote
        md_text = re.sub(
            "^(>[^\n]*?)(?<!<br>)\n\n", "\\1\n\n<br>\n\n", md_text, flags=re.MULTILINE
        )

        def displayable_width(val):
            vtxt = val
            # links just display the link text
            if "`" in val:
                return len(val)

            vtxt = re.sub(r"\[([^]]*?)\]\([^)]*?\)", r"\1", vtxt)
            # HTML tags only display the content
            vtxt = re.sub(r"<[^>]*?>", "", vtxt)
            # markdown **items** don't display the markers
            vtxt = re.sub(r"[`*_~]", "", vtxt)
            return len(vtxt) + 2

        # tables need a wrapper to set item spacing and the header needs
        # to have padding to set the column width
        def proctable(match):
            pieces = ['<div class="table">\n']
            column_len = {}
            for table_row in match.group(4).split("\n"):
                cols = table_row.split("|")[1:-1]
                for col_num, val in enumerate(cols):
                    val_len = displayable_width(val)
                    column_len[col_num] = max(val_len, column_len.get(col_num, 0))
            headers = match.group(3).split("|")[1:-1]
            padded = []
            for col_num, val in enumerate(headers):
                spaces = max(column_len.get(col_num, 0) - len(val), 0)
                padded.append(f"{val}{''.join(['&nbsp;'] * spaces)}")
            padded = ["", *padded, ""]
            pieces.append("|".join(padded))
            pieces.append(match.group(4))
            pieces.append("\n</div>")
            return "\n".join(pieces)

        md_text = re.sub(
            r"(^|(\n\n))(\|[^\n]+\n)((\|[^\n]+\n)+)(\n|$)",
            proctable,
            md_text,
        )

        # block highlight text with a different color
        if self.highlight_text:
            md_text = re.sub(
                f"(<.+?>[^<>]*?)({self.highlight_text})([^<>]*?<.+?>)",
                f'\\1<div class="color-{self.highlight_color}">{self.highlight_text}</div>\\3',
                md_text,
                flags=re.MULTILINE,
            )

        # short circuit on tag changes
        if "<" not in md_text:
            self.transform_out = md_text
            return md_text

        # <span size="smol">text</span> --> <div class="size-smol">text</div>
        md_text = re.sub(
            r'<span size="([^"]*?)">(.*?)</span>',
            r'<div class="size-\1">\2</div>',
            md_text,
            flags=re.DOTALL,
        )

        # <b>text</b> --> <div class="bold">text</div>
        md_text = re.sub(
            r"<b>(.*?)</b>", r'<div class="bold">\1</div>', md_text, flags=re.DOTALL
        )
        md_text = re.sub(
            r"<em>(.*?)</em>", r'<div class="bold">\1</div>', md_text, flags=re.DOTALL
        )

        # <i>text</i> --> *text*
        md_text = re.sub(
            r"<i>(.*?)</i>", r'<div class="italic">\1</div>', md_text, flags=re.DOTALL
        )

        # <tt>text</tt> --> `text`
        md_text = re.sub(
            r"<tt>(.*?)</tt>", r"<div class='tt'>\1</div>", md_text, flags=re.DOTALL
        )

        # <small>text</small> --> <div class="size-small">text</div>
        md_text = re.sub(
            r"<small>(.*?)</small>",
            r'<div class="size-small">\1</div>',
            md_text,
            flags=re.DOTALL,
        )

        # for some reason imgui_md doesn't parse divs that start at the
        # beginning of the line. luckily it also doesn't render &nbsp;
        md_text = re.sub(r"^( *>?)<", r"\1&nbsp;<", md_text, flags=re.MULTILINE)

        log.debug(f"[transform] in='{text_in}' out='{md_text}'")
        return md_text

    def render_selection_box(self, label_text, pos_x, pos_y):
        if not self.editable:
            return

        _, font_height = imgui.calc_text_size("M")
        draw_list = imgui.get_window_draw_list()
        lines = label_text.split("\n")
        line_start_pos = 0

        cursor_color = self.cursor_color.copy()
        if self.selection_start != self.selection_end:
            cursor_color.alpha = self.block_cursor_alpha

        for line in lines:
            line_end_pos = line_start_pos + len(line)
            if (
                self.selection_start <= line_end_pos
                and self.selection_end >= line_start_pos
            ):
                box_start = max(0, self.selection_start - line_start_pos)
                box_end = min(len(line), self.selection_end - line_start_pos)

                # draw cursor
                box_text = line[box_start:box_end]
                leader_text = line[:box_start]
                box_start_px, _ = imgui.calc_text_size(leader_text)
                box_width_px, _ = imgui.calc_text_size(box_text)
                draw_list.add_rect_filled(
                    (pos_x + box_start_px - 1, pos_y),
                    (
                        pos_x + box_start_px + box_width_px + 1,
                        pos_y + self.font_height + 2,
                    ),
                    ColorDB().backend.im_col32(cursor_color),
                )
            line_start_pos += len(line) + 1
            pos_y += font_height

    def render(self, wrap_width=None, highlight=None):
        extra_bit = ""
        if self.multiline and self.text and self.text[-1] == "\n":
            extra_bit = " "

        if type(self).imgui_font_atlas == {}:
            atlas = imgui.get_io().fonts
            fonts = atlas.fonts
            for f in fonts:
                fkey = _font_key(f)
                type(self).imgui_font_atlas[fkey] = f

        type(self).imgui_currently_rendering = self
        self.font_key_stack = []

        imgui.push_style_var(imgui.StyleVar_.item_spacing, (0, 0))
        imgui.begin_group()
        label_text = self.text
        if self.font_color:
            color = ColorDB().backend.im_col32(self.font_color)
            imgui.push_style_color(imgui.Col_.text, color)
            self.color_stack_depth += 1

        if highlight or (self.markdown_text and self.use_markup):
            # imgui_md draws underlines for H1 and H2 that need to
            # be clipped
            my_x = self.position_x + self.container.position_x
            my_y = self.position_y + self.container.position_y - 2
            draw_list = imgui.get_window_draw_list()
            draw_list.push_clip_rect(
                (my_x, my_y), (my_x + self.width, my_y + self.height + 4), True
            )
            if self.use_markup and self.markdown_text:
                md_text_in = self.markdown_text
            else:
                md_text_in = f"<div class='tt'>{self.text}</div>"

            # transform converts to better-renderable form
            # and also has some Pango compatibility shims
            if self.transform_in == md_text_in and highlight == self.highlight_text:
                md_text = self.transform_out
            else:
                self.transform_in = md_text_in
                self.highlight_text = highlight
                blocks = self.split_blocks(md_text_in)
                transformed_blocks = []
                for is_codeblock, b in blocks:
                    if is_codeblock:
                        transformed_blocks.append(self.transform_codeblock(b))
                    else:
                        transformed_blocks.append(self.transform_md(b))

                md_text = "\n".join(transformed_blocks)
                self.transform_out = md_text

            if self.markdown_text or self.text:
                imgui.push_style_var(imgui.StyleVar_.item_spacing, (0, 2))
                markdown.render(md_text)
                imgui.pop_style_var()

            if self.editable:
                txt_x, txt_y = imgui.get_item_rect_min()
                fkey = f"{default_tt_font_name}__regular"
                new_font = self.imgui_font_atlas.get(fkey)
                new_size = default_tt_font_size / self.scale_factor

                imgui.push_font(new_font, new_size)
                self.render_selection_box(label_text, txt_x, txt_y)
                imgui.pop_font()

            # check for stray fonts on the stack and get rid of them
            draw_list.pop_clip_rect()
        else:
            fkey = f"{default_tt_font_name}__regular"
            new_font = self.imgui_font_atlas.get(fkey)
            new_size = default_tt_font_size / self.scale_factor

            if new_font:
                imgui.push_font(new_font, new_size)
            else:
                log.debug(
                    f"[font] can't find {fkey} in {list(self.imgui_font_atlas.keys())}"
                )
            w, h = imgui.calc_text_size("M")
            self.font_width = w
            self.font_height = h

            if self.multiline and wrap_width:
                label_text = self.simple_wrap(
                    self.text, int(wrap_width / self.font_width)
                )
                self.wrapped_text = label_text
            else:
                self.wrapped_text = self.text

            if self.wrapped_text:
                imgui.text(self.wrapped_text + extra_bit)
            else:
                imgui.dummy((1, self.font_height))

            txt_x, txt_y = imgui.get_item_rect_min()
            self.render_selection_box(label_text, txt_x, txt_y)
            if new_font:
                imgui.pop_font()

            # text bounding box does not account for descenders
            imgui.dummy([1, 2])

        if self.font_color:
            imgui.pop_style_color()
            self.color_stack_depth -= 1

        if self.color_stack_depth > 0:
            imgui.pop_style_color(self.color_stack_depth)
        if self.font_stack_depth > 0:
            while self.font_stack_depth > 0:
                imgui.pop_font()
                self.font_stack_depth -= 1

        self.color_stack_depth = 0
        self.font_stack_depth = 0

        imgui.end_group()
        imgui.pop_style_var()

        w, h = imgui.get_item_rect_size()

        self.width = w
        self.height = h

    def set_single_line_mode(self, val):
        self.multiline = not val

    def set_activatable(self, val):
        pass

    def get_cursor_position(self):
        return self.cursor_pos

    def set_cursor_position(self, pos):
        self.cursor_pos = pos

    def set_cursor_visible(self, visible):
        self.cursor_visible = visible

    def set_cursor_color(self, color):
        pass

    def grab_focus(self):
        pass

    def hide(self):
        self.visible = False

    def show(self):
        self.visible = True

    def get_width(self):
        return self.width

    def get_height(self):
        return self.height

    def get_position(self):
        return (self.position_x, self.position_y)

    def set_position(self, x_pos, y_pos):
        self.position_x = x_pos
        self.position_y = y_pos

    def get_text(self):
        return self.text

    def set_text(self, text, notify=True):
        text_changed = text != self.text
        previous = self.text
        self.text = text
        self.markdown_text = None
        self.use_markup = False
        if text_changed and notify:
            MFPGUI().async_task(
                self.signal_emit(
                    "text-changed",
                    previous,
                    self.text,
                    imgui.calc_text_size(previous) if previous else (0, 0),
                    imgui.calc_text_size(self.text) if self.text else (0, 0),
                )
            )

    def set_markup(self, text, notify=True):
        text_changed = text == self.markdown_text
        previous = self.markdown_text
        self.markdown_text = text
        self.use_markup = True
        if text_changed and notify:
            MFPGUI().async_task(
                self.signal_emit(
                    "text-changed",
                    previous,
                    self.markdown_text,
                    imgui.calc_text_size(previous) if previous else (0, 0),
                    imgui.calc_text_size(self.markdown_text)
                    if self.markdown_text
                    else (0, 0),
                )
            )

    def set_reactive(self, is_reactive):
        pass

    def set_color(self, color):
        self.font_color = color

    def set_font_name(self, font_name):
        pass

    def get_property(self, propname):
        if hasattr(self, propname):
            return getattr(self, propname)
        return None

    def set_use_markup(self, use_markup):
        self.use_markup = use_markup

    def set_selection(self, start, end):
        self.selection_start = start
        self.selection_end = end
