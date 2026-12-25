"""Explicit 4090-only encoder options for a loopback card, never for app startup."""
# kbit/s and kbit VBV. None preserves the driver's normal buffer selection.
VARIANTS = {
    'P4Q68': (6800,'p4','qres',None),
    'P4F68': (6800,'p4','fullres',None),
    'P5S68': (6800,'p5',None,None),
    'P4B68': (6800,'p4',None,2040),
    'P4Q62': (6200,'p4','qres',None),
    'P4F62': (6200,'p4','fullres',None),
    'P5S62': (6200,'p5',None,None),
    'P5Q62': (6200,'p5','qres',None),
    'P6F62': (6200,'p6','fullres',None),
    'P4S53': (5300,'p4',None,None),
    'P4Q53': (5300,'p4','qres',None),
    'P4F53': (5300,'p4','fullres',None),
    'P5S53': (5300,'p5',None,None),
    'P5Q53': (5300,'p5','qres',None),
    'P6F53': (5300,'p6','fullres',None),
    'P4B53': (5300,'p4',None,1590),
}


# Follow-up: change only the size of the VBV at the same maximum bitrate.
BUFFERS = {f'B6{n:03}': (6800,'p4',None,n*68) for n in (12,18,24,36,48,60,80,100)}


def options(variant):
    pool = VARIANTS if variant in VARIANTS else BUFFERS
    if variant not in pool:
        raise ValueError('Expected registered variant')
    rate,preset,passes,buffer = pool[variant]
    opts = {'profile':'main','preset':preset}
    if passes:
        opts.update(multipass=passes)
    if buffer:
        opts.update(bufsize=f'{buffer}k',maxrate=f'{rate}k')
    return rate*1000,opts


def prepare(base,variant):
    """One process-local Main encoder. Preserve REMB below the selected ceiling."""
    rate,overrides = options(variant)

    class GridMain(base):
        sequence_headers = 0
        main_failures = 0

        @base.target_bitrate.setter
        def target_bitrate(self,value):
            base.target_bitrate.fset(self,min(value,rate))

        def _new_codec(self,width,height):
            ctx = super()._new_codec(width,height)
            expected = dict(profile='baseline',preset='p4',tune='ull',rc='cbr',bf='0',level='4.2',
                            delay='0',zerolatency='1',**{'rc-lookahead':'0','forced-idr':'1'})
            if ((width,height)!=(1080,1920) or ctx.gop_size!=100 or ctx.bit_rate>rate or
                    any(ctx.options.get(k)!=v for k,v in expected.items())):
                raise ValueError('Unexpected original codec')
            ctx.profile = 'Main'
            ctx.options = {**ctx.options,**overrides}
            return ctx

        def _encode_frame(self,frame,force_keyframe):
            for nal in super()._encode_frame(frame,force_keyframe):
                kind = nal[0]&31
                if kind==7:
                    if len(nal)<4 or nal[1]!=77 or nal[3]!=42:
                        self.main_failures += 1
                        raise ValueError('Unexpected Main parameter set')
                    self.sequence_headers += 1
                if kind in (1,5) and not self.sequence_headers:
                    self.main_failures += 1
                    raise ValueError('Missing Main parameter set')
                yield nal

    encoder = GridMain()
    if encoder.target_bitrate!=8_000_000:
        raise ValueError('Unexpected initial settings')
    encoder.target_bitrate = rate
    encoder.open_display()
    if encoder.codec.bit_rate!=rate or any(k in encoder.codec.options for k in overrides):
        raise ValueError('Trial settings not consumed')
    return encoder
