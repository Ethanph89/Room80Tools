"""Helpers for walking shader node trees the way Blender's glTF exporter does.

Upstream walks resolve reroutes and node-group boundaries transparently, so the analyzer only ever
sees "real" nodes. Each step remembers which group nodes it passed through so those can be marked too.
"""

from dataclasses import dataclass, field

MAX_VISITS = 4000
MAX_DEPTH = 96


@dataclass(eq=False)
class Visit:
    node: object                 # bpy.types.Node
    out: object                  # output socket of `node` that the link came from
    stack: tuple                 # group nodes we are inside (innermost last)
    via: list                    # [(group_or_reroute_node, stack)] passed through on the way here
    parent: "Visit" = None       # node downstream of this one (None for the first hop)
    in_socket: object = None     # input socket on the parent node (or the start socket) we came through
    children: list = field(default_factory=list)


def first_link(socket):
    """The link feeding an input socket, ignoring muted/invalid links."""
    if socket is None or not socket.is_linked:
        return None
    for link in socket.links:
        if getattr(link, "is_muted", False) or not link.is_valid:
            continue
        return link
    return None


def active_group_output(tree):
    outputs = [n for n in tree.nodes if n.type == 'GROUP_OUTPUT']
    for n in outputs:
        if n.is_active_output:
            return n
    return outputs[0] if outputs else None


def match_socket(sockets, ref):
    for s in sockets:
        if s.identifier == ref.identifier:
            return s
    for s in sockets:
        if s.name == ref.name and s.type == ref.type:
            return s
    return None


def resolve(socket, stack=()):
    """Follow the link into `socket` to the real node feeding it.

    Returns (node, output_socket, stack, via) or None when nothing real is connected.
    """
    via = []
    for _ in range(256):
        link = first_link(socket)
        if link is None:
            return None
        node, out = link.from_node, link.from_socket
        if node.type == 'REROUTE':
            via.append((node, stack))
            socket = node.inputs[0]
            continue
        if node.type == 'GROUP':
            tree = node.node_tree
            gout = active_group_output(tree) if tree is not None else None
            if gout is None:
                return None
            inner = match_socket(gout.inputs, out)
            if inner is None:
                return None
            via.append((node, stack))
            stack = stack + (node,)
            socket = inner
            continue
        if node.type == 'GROUP_INPUT':
            if not stack:
                return None
            group_node = stack[-1]
            stack = stack[:-1]
            outer = match_socket(group_node.inputs, out)
            if outer is None:
                return None
            socket = outer
            continue
        return node, out, stack, via
    return None


def dfs(socket, stack=()):
    """Pre-order depth-first walk upstream of an input socket (same order the exporter searches in).

    Returns a list of Visit. visits[0] is the node directly feeding `socket`.
    """
    visits = []

    def rec(sock, stk, parent, depth):
        if len(visits) >= MAX_VISITS or depth > MAX_DEPTH:
            return
        r = resolve(sock, stk)
        if r is None:
            return
        node, out, s, via = r
        v = Visit(node=node, out=out, stack=s, via=via, parent=parent, in_socket=sock)
        visits.append(v)
        if parent is not None:
            parent.children.append(v)
        for inp in node.inputs:
            if not getattr(inp, "enabled", True):
                continue
            if inp.is_linked:
                rec(inp, s, v, depth + 1)

    rec(socket, stack, None, 0)
    return visits


def child_through(visit, socket):
    """The visit feeding `visit.node` through one of its input sockets (matched by identifier)."""
    if socket is None:
        return None
    for c in visit.children:
        if c.in_socket is not None and c.in_socket.identifier == socket.identifier:
            return c
    return None


def subtree(visit):
    """`visit` and everything upstream of it."""
    out = []
    todo = [visit]
    while todo:
        v = todo.pop()
        out.append(v)
        todo.extend(v.children)
    return out


def path_to(visit):
    """Visits from the first hop down to `visit` (inclusive)."""
    chain = []
    v = visit
    while v is not None:
        chain.append(v)
        v = v.parent
    chain.reverse()
    return chain


def socket_default(socket):
    """A socket's own value, as the exporter would read it (colours lose their alpha)."""
    if socket is None or not hasattr(socket, "default_value"):
        return None
    if socket.type == 'RGBA':
        return tuple(socket.default_value)[:3]
    if socket.type == 'VALUE':
        return float(socket.default_value)
    if socket.type == 'VECTOR':
        return tuple(socket.default_value)
    return None


def constant(socket, stack=()):
    """The exporter's notion of a constant: an unlinked socket, or an RGB / Value node feeding it."""
    if socket is None:
        return None
    if first_link(socket) is None:
        return socket_default(socket)
    r = resolve(socket, stack)
    if r is None:
        return socket_default(socket)
    node, out, _s, _via = r
    if node.type == 'RGB' and socket.type in ('RGBA', 'SHADER'):
        return tuple(out.default_value)[:3]
    if node.type == 'VALUE' and socket.type == 'VALUE':
        return float(out.default_value)
    return None


def node_key(node, material):
    """Stable, plain-data key for a node: which tree it lives in plus its name."""
    tree = node.id_data
    if material is not None and material.node_tree is not None and tree == material.node_tree:
        return ("MAT", material.name_full, node.name)
    return ("GROUP", getattr(tree, "name_full", tree.name), node.name)


def tree_prefix(tree, material):
    if material is not None and material.node_tree is not None and tree == material.node_tree:
        return ("MAT", material.name_full)
    return ("GROUP", getattr(tree, "name_full", tree.name))


def iter_nodes(tree, stack=(), _seen=None):
    """Every node in a tree and inside its (non-muted) node groups, with the group stack."""
    if _seen is None:
        _seen = set()
    for node in tree.nodes:
        yield node, stack
        if node.type == 'GROUP' and node.node_tree is not None and not node.mute:
            ident = node.node_tree.as_pointer()
            if ident in _seen:
                continue
            _seen.add(ident)
            yield from iter_nodes(node.node_tree, stack + (node,), _seen)
            _seen.discard(ident)


def label(node):
    return node.label or getattr(node, "bl_label", "") or node.name


def find_input(node, *names):
    for name in names:
        s = node.inputs.get(name)
        if s is not None:
            return s
    return None
