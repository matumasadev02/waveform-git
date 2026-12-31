"""Bounded JUCE ValueTree stream codec. Opaque properties are never executed."""
from base64 import b64decode, b64encode
import math
import struct

LIMIT = 64 * 1024 * 1024
MAX_NODES = 250_000


class Invalid(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Invalid(message)


def count(n):
    require(0 <= n <= LIMIT, "Invalid length")
    size = (n.bit_length() + 7) // 8
    return bytes([size]) + n.to_bytes(size, "little")


def cstring(s):
    require(isinstance(s, str) and "\0" not in s, "Invalid string")
    return s.encode("utf-8") + b"\0"


def unpack_value(payload):
    # Retain width for 64-bit integers and raw bytes for binary/array/unknown variants.
    kind = payload[:1]
    if kind in (b"\x01", b"\x06"):
        width = 4 if kind == b"\x01" else 8
        require(len(payload) == 1 + width, "Invalid integer")
        n = int.from_bytes(payload[1:], "little", signed=True)
        return n if width == 4 else {"i64": n}
    if kind in (b"\x02", b"\x03"):
        require(len(payload) == 1, "Invalid bool")
        return kind == b"\x02"
    if kind == b"\x04":
        require(len(payload) == 9, "Invalid double")
        v = struct.unpack("<d", payload[1:])[0]
        if math.isfinite(v):
            return v
    if kind == b"\x05":
        require(payload.endswith(b"\0") and b"\0" not in payload[1:-1], "Invalid UTF-8 property")
        return payload[1:-1].decode("utf-8")
    return {"raw": b64encode(payload).decode("ascii")}


def pack_value(value):
    if type(value) is bool:
        return b"\x02" if value else b"\x03"
    if type(value) is int:
        return b"\x01" + value.to_bytes(4, "little", signed=True)
    if type(value) is float:
        require(math.isfinite(value), "Non-finite float")
        return b"\x04" + struct.pack("<d", value)
    if isinstance(value, str):
        return b"\x05" + cstring(value)
    if isinstance(value, dict) and set(value) == {"i64"} and type(value["i64"]) is int:
        return b"\x06" + value["i64"].to_bytes(8, "little", signed=True)
    require(isinstance(value, dict) and set(value) == {"raw"} and isinstance(value["raw"], str),
            "Unknown value in track JSON")
    payload = b64decode(value["raw"], validate=True)
    require(unpack_value(payload) == value, "Non-canonical opaque property")
    return payload


class Reader:
    def __init__(self, data):
        self.data = data
        self.pos = self.nodes = 0

    def take(self, n):
        start = self.pos
        self.pos += n
        require(self.pos <= len(self.data), "Truncated Edit")
        return self.data[start:self.pos]

    def size(self):
        width = self.take(1)[0]
        require(width <= 4, "Unsupported compressed length")
        n = int.from_bytes(self.take(width), "little")
        require(n <= LIMIT, "Excessive length")
        return n

    def string(self):
        end = self.data.find(b"\0", self.pos, self.pos + 4097)
        require(end > self.pos, "Missing or oversized node/property name")
        return self.take(end - self.pos + 1)[:-1].decode("utf-8")

    def read(self, depth=0):
        self.nodes += 1
        require(depth <= 96 and self.nodes <= MAX_NODES, "Tree too large")
        tag = self.string()
        props = {}
        n = self.size()
        require(n <= 65536, "Too many properties")
        for _ in range(n):
            key = self.string()
            require(key not in props, "Duplicate property")
            props[key] = unpack_value(self.take(self.size()))
        n = self.size()
        require(n <= MAX_NODES - self.nodes, "Too many children")
        return {"type": tag, "props": props, "children": [self.read(depth + 1) for _ in range(n)]}


def encode(root):
    out = bytearray()
    nodes = 0

    def write(node, depth):
        nonlocal nodes
        nodes += 1
        require(depth <= 96 and nodes <= MAX_NODES, "Tree too large")
        require(isinstance(node, dict) and set(node) == {"type", "props", "children"}, "Invalid node")
        props, children = node["props"], node["children"]
        require(node["type"] and isinstance(props, dict) and isinstance(children, list), "Invalid tree")
        out.extend(cstring(node["type"]))
        out.extend(count(len(props)))
        for k, value in props.items():
            require(k, "Empty key")
            out.extend(cstring(k))
            payload = pack_value(value)
            out.extend(count(len(payload)))
            out.extend(payload)
            require(len(out) <= LIMIT, "Edit exceeds size limit")
        out.extend(count(len(children)))
        for child in children:
            write(child, depth + 1)
    write(root, 0)
    require(len(out) <= LIMIT, "Edit exceeds size limit")
    return bytes(out)


def decode(data):
    require(len(data) <= LIMIT and data.startswith(b"EDIT\0"),
            "Expected a saved Waveform 14 binary .tracktionedit")
    reader = Reader(data)
    root = reader.read()
    require(reader.pos == len(data), "Unexpected data after Edit")
    require(str(root["props"].get("appVersion", "")).startswith("Waveform 14."),
            "Unsupported Waveform version")
    require(encode(root) == data, "Edit would not round-trip exactly")
    return root


def walk(node):
    yield node
    for child in node["children"]:
        yield from walk(child)


def ident(node):
    value = node["props"].get("id")
    return value.get("i64") if isinstance(value, dict) else value
