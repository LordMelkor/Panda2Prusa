"""Decode / re-encode triangle paint RLE strings (TriangleSelector serialization).

Bambu Studio's ``paint_color`` and PrusaSlicer's ``slic3rpe:mmu_segmentation`` share
this format (Bambu forked PrusaSlicer's TriangleSelector). The hex string is a
bitstream read nibble-by-nibble from the END of the string, bits LSB-first within
each nibble. Node grammar::

    node := split:2 ( state:2 [ext:4 if state==0b11, value ext+3]   -- leaf
                    | special_side:2 node{split+1} )                -- split

State 0 is "use the volume's extruder"; state N paints extruder N. Remapping paint
to different extruder numbers therefore requires rewriting leaf states in the
bitstream — the strings cannot be value-preserved when extruders are renumbered.
"""

from __future__ import annotations


class PaintError(ValueError):
    pass


def _walk(code, mapping, states):
    # A node header occupies exactly one nibble: split count in the low
    # two bits, state or side in the high two. Extended leaves use one more.
    digits = "0123456789ABCDEF"
    out = []
    pending = 1
    pos = len(code)
    while pending:
        pos -= 1
        if pos < 0:
            raise PaintError("truncated paint bitstream")
        try:
            header = int(code[pos], 16)
        except ValueError as exc:
            raise PaintError("non-hex character in paint string") from exc
        split = header & 3
        if split:
            pending += split  # consume this node and add split + 1 children
            if mapping is not None:
                out.append(digits[header])
            continue
        pending -= 1
        state = header >> 2
        if state == 3:
            pos -= 1
            if pos < 0:
                raise PaintError("truncated paint bitstream")
            try:
                state += int(code[pos], 16)
            except ValueError as exc:
                raise PaintError("non-hex character in paint string") from exc
        if states is not None:
            states.add(state)
        if mapping is not None:
            state = mapping.get(state, state)
            if not 0 <= state <= 18:
                raise PaintError(f"state {state} out of range for TriangleSelector encoding")
            if state < 3:
                out.append(digits[state << 2])
            else:
                out.extend(("C", digits[state - 3]))
    if code[:pos].strip("0"):
        raise PaintError("leftover data bits after root node")
    return "".join(reversed(out))


def transform_states(code: str, mapping: dict[int, int]) -> str:
    """Rewrite every leaf state through mapping; keep unassigned states."""
    return _walk(code, mapping, None)


def used_states(code: str) -> set[int]:
    """Return the set of leaf states referenced by one paint string."""
    states = set()
    _walk(code, None, states)
    return states
