"""Evaluates shader node chains with numpy.

Used two ways:
  * constant folding: a chain fed only by plain values becomes one plain value;
  * pixel baking: a chain that is a per-pixel function of image textures (Color Ramp, Hue/Saturation, Math, Mix…)
    is computed directly on the image's pixels, giving an exact new image without rendering.

Formulas follow Blender's own shader implementations (Cycles SVM / EEVEE GLSL).
"""

import math

import numpy as np

from . import graph as g

LUMA = np.array([0.2126, 0.7152, 0.0722], np.float32)
LUT_SIZE = 1024


class Unsupported(Exception):
    def __init__(self, reason, node=None):
        super().__init__(reason)
        self.reason = reason
        self.node = node


# --------------------------------------------------------------------------------------------- fields

class Field:
    """Values for one socket: shape (1, 1, C) for a constant or (H, W, C) for an image. C = 1 or 3."""

    __slots__ = ("a", "kind")

    def __init__(self, a, kind):
        self.a = np.asarray(a, dtype=np.float32)
        self.kind = kind  # 'VALUE' | 'RGBA' | 'VECTOR'

    @property
    def is_const(self):
        return self.a.shape[0] == 1 and self.a.shape[1] == 1

    def to(self, kind):
        if kind == self.kind or kind is None:
            return self
        a = self.a
        if kind == 'VALUE':
            if self.kind == 'RGBA':
                return Field((a[..., :3] @ LUMA)[..., None], 'VALUE')
            return Field(a[..., :3].mean(axis=-1, keepdims=True), 'VALUE')
        if self.kind == 'VALUE':
            return Field(np.repeat(a, 3, axis=-1), kind)
        return Field(a, kind)

    def value(self):
        """Python value for a constant field."""
        v = self.a.reshape(-1)
        return float(v[0]) if self.kind == 'VALUE' else tuple(float(x) for x in v[:3])


def const(v, kind):
    v = np.atleast_1d(np.asarray(v, dtype=np.float32))
    if kind == 'VALUE':
        v = v[:1]
    else:
        v = v[:3] if v.size >= 3 else np.repeat(v[:1], 3)
    return Field(v.reshape(1, 1, -1), kind)


def socket_kind(sock):
    return {'VALUE': 'VALUE', 'INT': 'VALUE', 'BOOLEAN': 'VALUE', 'RGBA': 'RGBA', 'VECTOR': 'VECTOR'}.get(sock.type)


def srgb_to_linear(c):
    c = np.asarray(c, np.float32)
    return np.where(c <= 0.04045, c / 12.92, ((np.maximum(c, 0) + 0.055) / 1.055) ** 2.4).astype(np.float32)


def linear_to_srgb(c):
    c = np.clip(np.asarray(c, np.float32), 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055).astype(np.float32)


# --------------------------------------------------------------------------------------------- colour helpers

def rgb_to_hsv(c):
    r, gg, b = c[..., 0], c[..., 1], c[..., 2]
    mx = np.maximum(np.maximum(r, gg), b)
    mn = np.minimum(np.minimum(r, gg), b)
    d = mx - mn
    v = mx
    s = np.where(mx != 0, d / np.where(mx != 0, mx, 1), 0)
    safe = np.where(d != 0, d, 1)
    cr, cg, cb = (mx - r) / safe, (mx - gg) / safe, (mx - b) / safe
    h = np.where(r == mx, cb - cg, np.where(gg == mx, 2.0 + cr - cb, 4.0 + cg - cr))
    h = (h / 6.0) % 1.0
    h = np.where(s != 0, h, 0)
    return np.stack([h, s, v], axis=-1).astype(np.float32)


def hsv_to_rgb(c):
    h, s, v = c[..., 0], c[..., 1], c[..., 2]
    h6 = (h % 1.0) * 6.0
    i = np.floor(h6)
    f = h6 - i
    p = v * (1 - s)
    q = v * (1 - s * f)
    t = v * (1 - s * (1 - f))
    i = i.astype(np.int32) % 6
    r = np.choose(i, [v, q, p, p, t, v])
    gg = np.choose(i, [t, v, v, q, p, p])
    b = np.choose(i, [p, p, t, v, v, q])
    out = np.stack([r, gg, b], axis=-1)
    return np.where((s == 0)[..., None], v[..., None], out).astype(np.float32)


def rgb_to_hsl(c):
    mx = c.max(axis=-1)
    mn = c.min(axis=-1)
    l = (mx + mn) / 2
    d = mx - mn
    s = np.where(d == 0, 0, d / np.where(l > 0.5, np.maximum(2 - mx - mn, 1e-8), np.maximum(mx + mn, 1e-8)))
    h = rgb_to_hsv(c)[..., 0]
    return np.stack([h, s, l], axis=-1).astype(np.float32)


def hsl_to_rgb(c):
    h, s, l = c[..., 0], c[..., 1], c[..., 2]
    v = l + s * np.minimum(l, 1 - l)
    sv = np.where(v > 0, 2 * (1 - l / np.where(v > 0, v, 1)), 0)
    return hsv_to_rgb(np.stack([h, sv, v], axis=-1))


def _lerp(a, b, t):
    return a + (b - a) * t


# --------------------------------------------------------------------------------------------- math node

def _safe_div(a, b):
    return np.where(b != 0, a / np.where(b != 0, b, 1), 0)


def _math(op, a, b, c):
    with np.errstate(all='ignore'):
        if op == 'ADD': return a + b
        if op == 'SUBTRACT': return a - b
        if op == 'MULTIPLY': return a * b
        if op == 'DIVIDE': return _safe_div(a, b)
        if op == 'MULTIPLY_ADD': return a * b + c
        if op == 'POWER':
            ok = (a >= 0) | (np.floor(b) == b)
            return np.where(ok, np.power(np.where(ok, a, 1), b), 0)
        if op == 'LOGARITHM':
            ok = (a > 0) & (b > 0) & (b != 1)
            return np.where(ok, np.log(np.where(ok, a, 1)) / np.log(np.where(ok, b, 2)), 0)
        if op == 'SQRT': return np.where(a > 0, np.sqrt(np.maximum(a, 0)), 0)
        if op == 'INVERSE_SQRT': return np.where(a > 0, 1 / np.sqrt(np.where(a > 0, a, 1)), 0)
        if op == 'ABSOLUTE': return np.abs(a)
        if op == 'EXPONENT': return np.exp(a)
        if op == 'MINIMUM': return np.minimum(a, b)
        if op == 'MAXIMUM': return np.maximum(a, b)
        if op == 'LESS_THAN': return (a < b).astype(np.float32)
        if op == 'GREATER_THAN': return (a > b).astype(np.float32)
        if op == 'SIGN': return np.sign(a)
        if op == 'COMPARE': return (np.abs(a - b) <= np.maximum(c, 1e-5)).astype(np.float32)
        if op in ('SMOOTH_MIN', 'SMOOTH_MAX'):
            if op == 'SMOOTH_MAX':
                a, b = -a, -b
            h = np.where(c != 0, np.maximum(c - np.abs(a - b), 0) / np.where(c != 0, c, 1), 0)
            r = np.minimum(a, b) - h * h * h * c * (1.0 / 6.0)
            return -r if op == 'SMOOTH_MAX' else r
        if op == 'ROUND': return np.floor(a + 0.5)
        if op == 'FLOOR': return np.floor(a)
        if op == 'CEIL': return np.ceil(a)
        if op == 'TRUNC': return np.trunc(a)
        if op == 'FRACT': return a - np.floor(a)
        if op == 'MODULO': return np.where(b != 0, np.fmod(a, np.where(b != 0, b, 1)), 0)
        if op == 'FLOORED_MODULO':
            return np.where(b != 0, a - np.floor(a / np.where(b != 0, b, 1)) * b, 0)
        if op == 'WRAP':
            rng = b - c
            return np.where(rng != 0, a - rng * np.floor((a - c) / np.where(rng != 0, rng, 1)), c)
        if op == 'SNAP': return np.where(b != 0, np.floor(a / np.where(b != 0, b, 1)) * b, 0)
        if op == 'PINGPONG':
            return np.where(b != 0, np.abs(((a - b) / np.where(b != 0, b * 2, 1)) % 1.0 * b * 2 - b), 0)
        if op == 'SINE': return np.sin(a)
        if op == 'COSINE': return np.cos(a)
        if op == 'TANGENT': return np.tan(a)
        if op == 'ARCSINE': return np.where(np.abs(a) <= 1, np.arcsin(np.clip(a, -1, 1)), 0)
        if op == 'ARCCOSINE': return np.where(np.abs(a) <= 1, np.arccos(np.clip(a, -1, 1)), 0)
        if op == 'ARCTANGENT': return np.arctan(a)
        if op == 'ARCTAN2': return np.arctan2(a, b)
        if op == 'SINH': return np.sinh(a)
        if op == 'COSH': return np.cosh(a)
        if op == 'TANH': return np.tanh(a)
        if op == 'RADIANS': return a * (math.pi / 180)
        if op == 'DEGREES': return a * (180 / math.pi)
    raise Unsupported(f"Math operation '{op.title()}'")


def _blend(mode, f, a, b):
    """Blender's colour mix blend modes (ramp_blend)."""
    with np.errstate(all='ignore'):
        if mode == 'MIX': return _lerp(a, b, f)
        if mode == 'ADD': return a + f * b
        if mode == 'MULTIPLY': return a * (1 - f + f * b)
        if mode == 'SUBTRACT': return a - f * b
        if mode == 'SCREEN': return 1 - (1 - f + f * (1 - b)) * (1 - a)
        if mode == 'DIVIDE': return np.where(b != 0, (1 - f) * a + f * a / np.where(b != 0, b, 1), a)
        if mode == 'DIFFERENCE': return _lerp(a, np.abs(a - b), f)
        if mode == 'EXCLUSION': return np.maximum(_lerp(a, a + b - 2 * a * b, f), 0)
        if mode == 'DARKEN': return _lerp(a, np.minimum(a, b), f)
        if mode == 'LIGHTEN': return _lerp(a, np.maximum(a, b), f)
        if mode == 'OVERLAY':
            return np.where(a < 0.5, a * (1 - f + 2 * f * b), 1 - (1 - f + 2 * f * (1 - b)) * (1 - a))
        if mode == 'DODGE':
            tmp = 1 - f * b
            return np.where(a != 0, np.where(tmp <= 0, 1, np.minimum(a / np.where(tmp > 0, tmp, 1), 1)), a)
        if mode == 'BURN':
            tmp = (1 - f) + f * b
            return np.where(tmp <= 0, 0, np.clip(1 - (1 - a) / np.where(tmp > 0, tmp, 1), 0, 1))
        if mode == 'SOFT_LIGHT':
            scr = 1 - (1 - b) * (1 - a)
            return (1 - f) * a + f * ((1 - a) * b * a + a * scr)
        if mode == 'LINEAR_LIGHT': return a + f * (2 * b - 1)
        if mode in ('HUE', 'SATURATION', 'VALUE', 'COLOR'):
            ha, hb = rgb_to_hsv(np.broadcast_to(a, np.broadcast(a, b).shape)), \
                rgb_to_hsv(np.broadcast_to(b, np.broadcast(a, b).shape))
            out = ha.copy()
            if mode == 'HUE':
                out[..., 0] = np.where(hb[..., 1] != 0, hb[..., 0], ha[..., 0])
            elif mode == 'SATURATION':
                out[..., 1] = np.where(ha[..., 1] != 0, _lerp(ha[..., 1], hb[..., 1], f[..., 0]), ha[..., 1])
                return hsv_to_rgb(out)
            elif mode == 'VALUE':
                out[..., 2] = _lerp(ha[..., 2], hb[..., 2], f[..., 0])
                return hsv_to_rgb(out)
            else:
                out[..., 0] = np.where(hb[..., 1] != 0, hb[..., 0], ha[..., 0])
                out[..., 1] = np.where(hb[..., 1] != 0, hb[..., 1], ha[..., 1])
            return _lerp(a, hsv_to_rgb(out), f)
    raise Unsupported(f"Mix blend mode '{mode.title()}'")


# --------------------------------------------------------------------------------------------- evaluator

class Evaluator:
    """Evaluate the value arriving at one input socket.

    After `evaluate()`:
      * `uv` holds the texture-coordinate setup shared by every image used ({'mapping': node or None, 'uv': name})
      * `size` is the (height, width) of the result when it isn't constant.
    """

    def __init__(self, max_res=2048):
        self.max_res = max_res
        self.uv = None
        self._uv_key = None
        self.size = None
        self._dry = False
        self._images = []
        self._pixels_cache = {}
        self._memo = {}
        self.images_used = []

    # ---- public

    def check(self, socket, stack=(), kind=None):
        """Raise Unsupported if this input can't be evaluated. Cheap: no pixels are read."""
        self._reset(dry=True)
        self._input(socket, stack)

    def evaluate(self, socket, stack=(), kind=None):
        self._reset(dry=True)
        self._input(socket, stack)
        images = list(self._images)
        self.images_used = images
        if images:
            h = max(im.size[1] for im in images)
            w = max(im.size[0] for im in images)
            scale = min(1.0, self.max_res / max(h, w, 1))
            self.size = (max(1, int(round(h * scale))), max(1, int(round(w * scale))))
        uv, uv_key = self.uv, self._uv_key
        self._reset(dry=False)
        self.uv, self._uv_key = uv, uv_key
        f = self._input(socket, stack)
        return f.to(kind or socket_kind(socket))

    def _reset(self, dry):
        self._dry = dry
        self._images = []
        self._memo = {}
        self.uv = None
        self._uv_key = None

    # ---- sockets

    def _input(self, sock, stack):
        kind = socket_kind(sock)
        if kind is None:
            raise Unsupported(f"'{sock.name}' is a {sock.type.lower()} input")
        r = g.resolve(sock, stack)
        if r is None:
            return const(sock.default_value if hasattr(sock, "default_value") else 0.0, kind)
        node, out, s, _via = r
        return self._output(node, out, s).to(kind)

    def _in(self, node, stack, name, enabled_only=True):
        for s in node.inputs:
            if (s.identifier == name or s.name == name) and (s.enabled or not enabled_only):
                return self._input(s, stack)
        raise Unsupported(f"'{g.label(node)}' has no input '{name}'")

    def _output(self, node, out, stack):
        key = (node.as_pointer(), out.identifier, tuple(n.as_pointer() for n in stack))
        hit = self._memo.get(key)
        if hit is not None:
            return hit
        if node.mute:
            res = self._muted(node, out, stack)
        else:
            fn = getattr(self, "_n_" + node.type, None)
            if fn is None:
                raise Unsupported(f"'{g.label(node)}' can't be computed from pixels", node)
            res = fn(node, out, stack)
        self._memo[key] = res
        return res

    def _muted(self, node, out, stack):
        for link in node.internal_links:
            if link.to_socket == out:
                return self._input(link.from_socket, stack)
        return const(0.0, socket_kind(out) or 'VALUE')

    # ---- leaves

    def _n_VALUE(self, node, out, stack):
        return const(out.default_value, 'VALUE')

    def _n_RGB(self, node, out, stack):
        return const(tuple(out.default_value)[:3], 'RGBA')

    def _n_TEX_IMAGE(self, node, out, stack):
        im = node.image
        if im is None:
            raise Unsupported("an Image Texture node has no image", node)
        if node.projection != 'FLAT':
            raise Unsupported(f"'{im.name}' uses {node.projection.title()} projection", node)
        if im.source not in ('FILE', 'GENERATED'):
            raise Unsupported(f"'{im.name}' is a {im.source.lower()} image", node)
        self._use_uv(node, stack)
        if self._dry:
            if im not in self._images:
                self._images.append(im)
            return const(0.5, 'VALUE' if out.identifier == 'Alpha' else 'RGBA')
        px = self._pixels(im)
        if out.identifier == 'Alpha':
            return Field(px[..., 3:4], 'VALUE')
        return Field(px[..., :3], 'RGBA')

    def _use_uv(self, node, stack):
        mapping = None
        uv = None
        sock = node.inputs.get('Vector')
        r = g.resolve(sock, stack) if sock is not None else None
        if r is not None and r[0].type == 'MAPPING' and not r[0].mute:
            mapping = r[0]
            for name in ('Location', 'Rotation', 'Scale'):
                if g.first_link(mapping.inputs[name]) is not None:
                    raise Unsupported("a Mapping node's values are driven by other nodes", mapping)
            r = g.resolve(mapping.inputs['Vector'], r[2])
        if r is not None:
            n, o = r[0], r[1]
            if n.type == 'UVMAP':
                uv = n.uv_map or None
            elif n.type == 'TEX_COORD' and o.identifier == 'UV':
                uv = None
            elif n.type == 'ATTRIBUTE' and n.attribute_type == 'GEOMETRY':
                uv = n.attribute_name or None
            else:
                raise Unsupported(f"an image is placed with '{g.label(n)}' instead of UVs", n)
        key = (uv,) + (() if mapping is None else (
            mapping.vector_type, tuple(round(x, 6) for x in mapping.inputs['Location'].default_value),
            tuple(round(x, 6) for x in mapping.inputs['Rotation'].default_value),
            tuple(round(x, 6) for x in mapping.inputs['Scale'].default_value)))
        if self._uv_key is None:
            self._uv_key = key
            self.uv = {"mapping": mapping, "uv": uv}
        elif key != self._uv_key:
            raise Unsupported("the images use different Mapping or UV maps")

    def _pixels(self, im):
        hit = self._pixels_cache.get(im.name_full)
        if hit is not None:
            return hit
        w, h = im.size
        if not w or not h:
            raise Unsupported(f"couldn't read the pixels of '{im.name}'")
        buf = np.empty(w * h * 4, np.float32)
        im.pixels.foreach_get(buf)
        px = buf.reshape(h, w, 4)
        cs = im.colorspace_settings
        if not im.is_float and not cs.is_data and "linear" not in cs.name.lower():
            px = px.copy()
            px[..., :3] = srgb_to_linear(px[..., :3])
        if self.size is not None and (h, w) != self.size:
            px = _resample(px, self.size)
        self._pixels_cache[im.name_full] = px
        return px

    # ---- converters & colour nodes

    def _n_MATH(self, node, out, stack):
        a = self._input(node.inputs[0], stack).a
        b = self._input(node.inputs[1], stack).a
        c = self._input(node.inputs[2], stack).a
        r = _math(node.operation, a, b, c).astype(np.float32)
        if node.use_clamp:
            r = np.clip(r, 0, 1)
        return Field(r, 'VALUE')

    def _n_MIX(self, node, out, stack):
        dt = node.data_type
        if dt == 'FLOAT':
            f = self._in(node, stack, 'Factor_Float').a
            if node.clamp_factor:
                f = np.clip(f, 0, 1)
            a, b = self._in(node, stack, 'A_Float').a, self._in(node, stack, 'B_Float').a
            return Field(_lerp(a, b, f), 'VALUE')
        if dt == 'VECTOR':
            fid = 'Factor_Vector' if node.factor_mode == 'NON_UNIFORM' else 'Factor_Float'
            f = self._in(node, stack, fid).a
            if node.clamp_factor:
                f = np.clip(f, 0, 1)
            a, b = self._in(node, stack, 'A_Vector').a, self._in(node, stack, 'B_Vector').a
            return Field(_lerp(a, b, f), 'VECTOR')
        if dt == 'RGBA':
            f = self._in(node, stack, 'Factor_Float').a
            if node.clamp_factor:
                f = np.clip(f, 0, 1)
            a = self._in(node, stack, 'A_Color').a
            b = self._in(node, stack, 'B_Color').a
            r = _blend(node.blend_type, f, a, b)
            if node.clamp_result:
                r = np.clip(r, 0, 1)
            return Field(r, 'RGBA')
        raise Unsupported(f"Mix node in {dt.title()} mode", node)

    def _n_MIX_RGB(self, node, out, stack):
        f = self._in(node, stack, 'Fac').a
        a = self._in(node, stack, 'Color1').a
        b = self._in(node, stack, 'Color2').a
        r = _blend(node.blend_type, np.clip(f, 0, 1), a, b)
        if node.use_clamp:
            r = np.clip(r, 0, 1)
        return Field(r, 'RGBA')

    def _n_VALTORGB(self, node, out, stack):
        fac = np.clip(self._in(node, stack, 'Fac').a[..., 0], 0, 1)
        lut = self._ramp_lut(node)
        idx = fac * (LUT_SIZE - 1)
        i0 = np.floor(idx).astype(np.int32)
        i1 = np.minimum(i0 + 1, LUT_SIZE - 1)
        t = (idx - i0)[..., None]
        res = lut[i0] * (1 - t) + lut[i1] * t
        if out.identifier == 'Alpha':
            return Field(res[..., 3:4], 'VALUE')
        return Field(res[..., :3], 'RGBA')

    def _ramp_lut(self, node):
        ramp = node.color_ramp
        return np.array([tuple(ramp.evaluate(i / (LUT_SIZE - 1))) for i in range(LUT_SIZE)], np.float32)

    def _curve_lut(self, mapping, curve):
        xs = np.linspace(0.0, 1.0, LUT_SIZE, dtype=np.float32)
        return xs, np.array([mapping.evaluate(curve, float(x)) for x in xs], np.float32)

    def _n_CURVE_RGB(self, node, out, stack):
        fac = self._in(node, stack, 'Fac').a
        col = self._in(node, stack, 'Color').a
        m = node.mapping
        m.initialize()
        black = np.array(tuple(m.black_level), np.float32)[:3]
        white = np.array(tuple(m.white_level), np.float32)[:3]
        x = (col - black) / np.where(white - black != 0, white - black, 1)
        xs, combined = self._curve_lut(m, m.curves[3])
        res = np.empty(np.broadcast(x, fac).shape[:-1] + (3,), np.float32)
        for ch in range(3):
            v = np.interp(x[..., ch], xs, combined)
            xs2, lut = self._curve_lut(m, m.curves[ch])
            res[..., ch] = np.interp(v, xs2, lut)
        return Field(_lerp(col, res, fac), 'RGBA')

    def _n_CURVE_FLOAT(self, node, out, stack):
        fac = self._in(node, stack, 'Factor').a
        v = self._in(node, stack, 'Value').a
        m = node.mapping
        m.initialize()
        xs, lut = self._curve_lut(m, m.curves[0])
        return Field(_lerp(v, np.interp(v, xs, lut).astype(np.float32), fac), 'VALUE')

    def _n_HUE_SAT(self, node, out, stack):
        hue = self._in(node, stack, 'Hue').a[..., 0]
        sat = self._in(node, stack, 'Saturation').a[..., 0]
        val = self._in(node, stack, 'Value').a[..., 0]
        fac = self._in(node, stack, 'Fac').a
        col = self._in(node, stack, 'Color').a
        hsv = rgb_to_hsv(np.broadcast_to(col, np.broadcast(col, hue[..., None]).shape))
        hsv[..., 0] = (hsv[..., 0] + hue + 0.5) % 1.0
        hsv[..., 1] = np.clip(hsv[..., 1] * sat, 0, 1)
        hsv[..., 2] = hsv[..., 2] * val
        return Field(np.maximum(_lerp(col, hsv_to_rgb(hsv), fac), 0), 'RGBA')

    def _n_INVERT(self, node, out, stack):
        fac = self._in(node, stack, 'Fac').a
        col = self._in(node, stack, 'Color').a
        return Field(_lerp(col, 1 - col, fac), 'RGBA')

    def _n_BRIGHTCONTRAST(self, node, out, stack):
        col = self._in(node, stack, 'Color').a
        bright = self._in(node, stack, 'Bright').a
        contrast = self._in(node, stack, 'Contrast').a
        a = 1 + contrast
        b = bright - contrast * 0.5
        return Field(np.maximum(a * col + b, 0), 'RGBA')

    def _n_GAMMA(self, node, out, stack):
        col = self._in(node, stack, 'Color').a
        gamma = self._in(node, stack, 'Gamma').a
        with np.errstate(all='ignore'):
            return Field(np.where(col > 0, np.power(np.maximum(col, 0), gamma), col), 'RGBA')

    def _n_RGBTOBW(self, node, out, stack):
        col = self._in(node, stack, 'Color').a
        return Field((col[..., :3] @ LUMA)[..., None], 'VALUE')

    def _n_CLAMP(self, node, out, stack):
        v = self._in(node, stack, 'Value').a
        lo = self._in(node, stack, 'Min').a
        hi = self._in(node, stack, 'Max').a
        if node.clamp_type == 'RANGE':
            lo, hi = np.minimum(lo, hi), np.maximum(lo, hi)
        return Field(np.minimum(np.maximum(v, lo), hi), 'VALUE')

    def _n_MAP_RANGE(self, node, out, stack):
        if node.data_type != 'FLOAT':
            raise Unsupported("Map Range in vector mode", node)
        v = self._in(node, stack, 'Value').a
        fmin, fmax = self._in(node, stack, 'From Min').a, self._in(node, stack, 'From Max').a
        tmin, tmax = self._in(node, stack, 'To Min').a, self._in(node, stack, 'To Max').a
        mode = node.interpolation_type
        if mode in ('LINEAR', 'STEPPED'):
            f = _safe_div(v - fmin, fmax - fmin)
            if mode == 'STEPPED':
                steps = self._in(node, stack, 'Steps').a
                f = np.where(steps > 0, np.floor(f * (steps + 1)) / np.where(steps > 0, steps, 1), 0)
        else:
            lo, hi = np.minimum(fmin, fmax), np.maximum(fmin, fmax)
            t = np.clip(_safe_div(v - lo, hi - lo), 0, 1)
            f = t * t * (3 - 2 * t) if mode == 'SMOOTHSTEP' else t * t * t * (t * (t * 6 - 15) + 10)
            f = np.where(fmin > fmax, 1 - f, f)
        r = tmin + f * (tmax - tmin)
        if node.clamp and mode in ('LINEAR', 'STEPPED'):
            r = np.clip(r, np.minimum(tmin, tmax), np.maximum(tmin, tmax))
        return Field(r, 'VALUE')

    def _n_SEPARATE_COLOR(self, node, out, stack):
        col = self._in(node, stack, 'Color').a
        mode = getattr(node, 'mode', 'RGB')
        if mode == 'HSV':
            col = rgb_to_hsv(col)
        elif mode == 'HSL':
            col = rgb_to_hsl(col)
        idx = {'Red': 0, 'Green': 1, 'Blue': 2}.get(out.identifier)
        if idx is None:
            raise Unsupported("Separate Color output", node)
        return Field(col[..., idx:idx + 1], 'VALUE')

    _n_SEPRGB = _n_SEPARATE_COLOR

    def _n_COMBINE_COLOR(self, node, out, stack):
        chans = [self._in(node, stack, n).a for n in ('Red', 'Green', 'Blue')]
        shape = np.broadcast(*chans).shape
        col = np.concatenate([np.broadcast_to(c, shape) for c in chans], axis=-1)
        mode = getattr(node, 'mode', 'RGB')
        if mode == 'HSV':
            col = hsv_to_rgb(col)
        elif mode == 'HSL':
            col = hsl_to_rgb(col)
        return Field(col, 'RGBA')

    _n_COMBRGB = _n_COMBINE_COLOR

    def _n_SEPXYZ(self, node, out, stack):
        v = self._in(node, stack, 'Vector').a
        idx = {'X': 0, 'Y': 1, 'Z': 2}[out.identifier]
        return Field(v[..., idx:idx + 1], 'VALUE')

    def _n_COMBXYZ(self, node, out, stack):
        chans = [self._in(node, stack, n).a for n in ('X', 'Y', 'Z')]
        shape = np.broadcast(*chans).shape
        return Field(np.concatenate([np.broadcast_to(c, shape) for c in chans], axis=-1), 'VECTOR')


def _resample(px, size):
    """Bilinear resample with wrap-around (textures tile)."""
    h, w = px.shape[:2]
    th, tw = size
    ys = (np.arange(th, dtype=np.float32) + 0.5) * h / th - 0.5
    xs = (np.arange(tw, dtype=np.float32) + 0.5) * w / tw - 0.5
    y0 = np.floor(ys).astype(np.int64)
    x0 = np.floor(xs).astype(np.int64)
    fy = (ys - y0)[:, None, None]
    fx = (xs - x0)[None, :, None]
    y0m, y1m = y0 % h, (y0 + 1) % h
    x0m, x1m = x0 % w, (x0 + 1) % w
    top = px[y0m][:, x0m] * (1 - fx) + px[y0m][:, x1m] * fx
    bot = px[y1m][:, x0m] * (1 - fx) + px[y1m][:, x1m] * fx
    return (top * (1 - fy) + bot * fy).astype(np.float32)
