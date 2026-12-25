"""Multiple independent counter captures within a clock calibration bracket."""
from rtc_receive_counters import observe, read_samples


def read_segments(lines, *, count=7, seconds=70, index=12):
    """Only separate blocks as recorded. Do not split a rejected long trace."""
    chunks, partial = [], []
    for line in lines:
        if not partial and line.strip() != f"wlan2,{index},{seconds},40":
            raise ValueError("unexpected segment header")
        partial.append(line)
        if len(partial) > 35 * seconds + 2:
            raise ValueError("segment size")
        if not line.startswith("end,"):
            continue
        current = read_samples(partial)
        if chunks:
            before, after = chunks[-1].records[-1], current.records[0]
            if after[0] <= before[0] or any(y < x for x, y in zip(before[2:], after[2:])):
                raise ValueError("segment clock or counter reset")
        if len(chunks) >= count:
            raise ValueError("extra segment")
        chunks.append(current)
        partial = []
    if partial or len(chunks) != count:
        raise ValueError("incomplete segments")
    return chunks


def observe_one(samples, window, offsets, *, index, udp):
    """A complete neighbourhood must fit within one original recording."""
    values = [observe(piece, window, offsets, index=index, udp=udp) for piece in samples]
    matches = [v for v in values if v['sample'] != "outside"]
    if len(matches) > 1:
        raise ValueError("ambiguous window")
    return matches[0] if matches else {"sample": "outside"}
