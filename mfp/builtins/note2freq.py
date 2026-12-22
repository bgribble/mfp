#! /usr/bin/env python
'''
p_note2freq.py:  Convert a NoteOn or note number to freq in Hz

Copyright (c) 2012 Bill Gribble <grib@billgribble.com>
'''

from .. import Bang, Uninit, midi, scale
from ..mfp_app import MFPApp
from ..processor import Processor


class Note2Freq(Processor):
    '''
    [midi.note2freq] converts a MIDI note to a frequency
    Parameters:
            scale: a subclass of Scale (defaults to Chromatic)
            tuning: an instance of Tuning (defaults to EqualTemper12)
    '''
    doc_tooltip_obj = "Convert a MIDI note or note number to a frequency"
    doc_tooltip_inlet = [
        "Note or note number",
        "Scale (number to note name) (default: Chromatic 60=C4)"
        "Tuning (note name to frequency) (default: Equal Temperament A4=440"
    ]
    doc_tooltip_outlet = ["Frequency output"]

    def __init__(self, init_type, init_args, patch, scope, name, defs=None):
        extra=defs or {}
        initargs, kwargs = patch.parse_args(init_args, **extra)
        if kwargs.get('scale'):
            self.scale = kwargs.get('scale')
        else:
            self.scale = scale.Chromatic()

        if kwargs.get('tuning'):
            self.tuning = kwargs.get('tuning')
        else:
            self.tuning = scale.EqualTemper12()
        Processor.__init__(self, 3, 1, init_type, init_args, patch, scope, name, defs)

    async def trigger(self):
        if self.inlets[1] is not Uninit:
            self.scale = self.inlets[1]
            self.inlets[1] = Uninit

        if self.inlets[2] is not Uninit:
            self.tuning = self.inlets[2]
            self.inlets[2] = Uninit

        inval = self.inlets[0]
        note = None
        if isinstance(inval, midi.Note):
            note = inval.key
        elif isinstance(inval, (float, int)):
            note = int(inval)

        if note is not None:
            freq = self.tuning.freq(*self.scale.from_midi_key(note))
            self.outlets[0] = freq

def register():
    MFPApp().register("note2freq", Note2Freq)
    MFPApp().register("midi.note2freq", Note2Freq)
