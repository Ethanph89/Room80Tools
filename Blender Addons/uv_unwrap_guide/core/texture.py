"""Pixels for the starting texture (numpy only).

Blender images store rows bottom to top, so UV (0, 0) is pixel row 0, column 0 and no flipping is needed.
"""

import numpy as np

BACKGROUND = 0.5    # mid grey, in the image's own (sRGB) values
WIRE = 0.40         # edges inside a piece
OUTLINE = 0.06      # piece borders (seams)
MAX_SAMPLES = 40_000_000


def plain_pixels(size, value=BACKGROUND):
    """A flat grey RGBA image, flattened for ``Image.pixels.foreach_set``."""
    out = np.full((size * size, 4), value, np.float32)
    out[:, 3] = 1.0
    return out.ravel()


def _stamp(img, a, b, width, value):
    """Draw segments ``a -> b`` (pixel coordinates) into the 2D array ``img``, ``width`` pixels wide."""
    size = img.shape[0]
    if len(a) == 0:
        return
    d = b - a
    length = np.sqrt((d * d).sum(1))
    n = np.minimum(np.ceil(length * 2.0).astype(np.int64), 4 * size) + 1
    total = int(n.sum())
    if total > MAX_SAMPLES:          # a huge, dense mesh: thin out the samples rather than run out of memory
        n = np.maximum(1, (n * (MAX_SAMPLES / total)).astype(np.int64))
        total = int(n.sum())
    seg = np.repeat(np.arange(len(n)), n)
    start = np.repeat(np.cumsum(n) - n, n)
    t = (np.arange(total) - start) / np.repeat(np.maximum(n - 1, 1), n)
    p = np.floor(a[seg] + d[seg] * t[:, None]).astype(np.int64)
    lo = -(width // 2)
    for dy in range(lo, lo + width):
        for dx in range(lo, lo + width):
            x = p[:, 0] + dx
            y = p[:, 1] + dy
            ok = (x >= 0) & (x < size) & (y >= 0) & (y < size)
            img[y[ok], x[ok]] = value


def outline_pixels(md, uv, size):
    """Grey with the UV layout drawn on it: thin lines for edges inside a piece, thicker dark lines on the borders.

    Returns a flattened RGBA float32 array for ``Image.pixels.foreach_set``.
    """
    img = np.full((size, size), BACKGROUND, np.float32)
    if uv is not None and md.nl:
        uv = np.asarray(uv, np.float64)
        inside = md.uv_continuous(uv)
        border = ~inside[md.loop_edge]
        a = uv * size
        b = uv[md.loop_next] * size
        # Edges inside a piece appear once per side with the same UVs: draw them once.
        first = md.edge_loop[md.loop_edge, 0] == np.arange(md.nl)
        wire = ~border & first
        _stamp(img, a[wire], b[wire], 1, WIRE)
        _stamp(img, a[border], b[border], max(1, size // 1024), OUTLINE)
    out = np.empty((size * size, 4), np.float32)
    out[:, :3] = img.reshape(-1, 1)
    out[:, 3] = 1.0
    return out.ravel()
