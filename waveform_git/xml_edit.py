"""Read a Waveform 14 XML save and recover performance types from the packed song.

Waveform can emit XML after opening a binary Edit. XML has no variant widths.
Never publish its device/plugin data or use an Edit path as a shared project ID.
"""
from collections import defaultdict, deque
import math
from pathlib import Path
from xml.parsers import expat

from .native import Invalid, LIMIT, MAX_NODES, ident, require

CLIPS = {"AUDIOCLIP", "MIDICLIP"}
TIMING = {"TEMPOSEQUENCE", "PITCHSEQUENCE"}


def decode_xml(data):
    """Accept UTF-8 element trees with attributes, including JUCE's base64: prefix."""
    require(0 < len(data) <= LIMIT, "Invalid XML size")
    text = data.decode("utf-8-sig")
    require("<!" not in text and "\0" not in text, "XML declarations, DTDs and entities are unsupported")
    # Namespace processing is deliberately off. 'base64:layout' has no xmlns.
    parser = expat.ParserCreate()
    stack, roots = [], []
    count = 0

    def start(tag, attrs):
        nonlocal count
        count += 1
        require(len(stack) <= 96 and count <= MAX_NODES and len(attrs) <= 65536,
                "XML tree too large")
        require(":" not in tag and all(":" not in k or k.startswith("base64:") for k in attrs),
                "Unsupported XML namespace")
        if "id" in attrs:
            value = attrs["id"]
            require(value.isascii() and value.isdecimal() and len(value) <= 19
                    and 0 < int(value) < 2**63, "Invalid XML node ID")
            attrs["id"] = {"i64": int(value)}
        node = {"type": tag, "props": attrs, "children": []}
        (stack[-1]["children"] if stack else roots).append(node)
        stack.append(node)

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _: stack.pop()
    parser.CharacterDataHandler = lambda s: require(not s.strip(), "Unexpected XML text")
    parser.ProcessingInstructionHandler = lambda *_: require(False, "Unexpected XML instruction")
    try:
        parser.Parse(text, True)
    except expat.ExpatError as exc:
        raise Invalid(f"Invalid Waveform XML: {exc}") from exc
    require(len(roots) == 1 and roots[0]["type"] == "EDIT"
            and roots[0]["props"].get("appVersion", "").startswith("Waveform 14."),
            "Expected a Waveform 14 XML Edit")
    return roots[0]


def _typed(tag, name, value, old):
    if name == "source" and tag == "AUDIOCLIP":
        return value
    if name == "id":
        return value["i64"] if type(old) is int else value
    require(not name.startswith("base64:") and not isinstance(old, dict),
            f"Cannot restore binary XML property {tag}.{name}")
    if isinstance(old, str):
        return value
    if type(old) is bool or (old is None and name in {"disabled", "oneShot"}):
        require(value in {"0", "1", "true", "false"}, f"Invalid boolean {tag}.{name}")
        return value in {"1", "true"}
    if type(old) is float or (old is None and name in {
            "start", "length", "offset", "speed", "pan", "gain", "b", "l", "numBeats", "bpm"}):
        number = float(value)
        require(math.isfinite(number), f"Non-finite {tag}.{name}")
        # The XML writer rounds doubles. Keep the native value within serialization noise.
        if old is not None and math.isclose(number, old, rel_tol=2e-15, abs_tol=1e-15):
            return old
        return number
    if type(old) is int or (old is None and (name in {
            "sync", "elastiqueMode", "proxyAllowed", "currentTake", "rootNote", "numerator",
            "denominator", "inMarker", "outMarker", "channelNumber", "ver"}
            or (tag == "NOTE" and name in {"p", "v", "c"})
            or (tag == "CONTROL" and name in {"type", "val"}))):
        number = int(value)
        require(-2**31 <= number < 2**31, f"Invalid integer {tag}.{name}")
        return number
    return value


def _restore(node, original=None):
    tag, raw = node["type"], node["props"]
    old = original["props"] if original else {}
    # Keep the exact property order of existing clips whenever possible.
    props = {k: _typed(tag, k, raw[k], old.get(k)) for k in (old | raw) if k in raw}
    siblings = defaultdict(deque)
    if original:
        for c in original["children"]:
            siblings[(c["type"], ident(c))].append(c)
    children = []
    for c in node["children"]:
        matches = siblings[(c["type"], ident(c))]
        if (tag == "MIDICLIP" and original and not matches and c["type"] == "PATTERNGENERATOR"
                and not c["props"] and c["children"] == [
                    {"type": "PROGRESSION", "props": {}, "children": []}]):
            # Waveform 14.1.27 creates this empty placeholder when saving a plain MIDI clip.
            continue
        children.append(_restore(c, matches.popleft() if matches else None))
    return {"type": tag, "props": props, "children": children}


def prepare_xml(incoming, home, old, edit, base, saved):
    """Bind the path-based ID to the exact local checkout before interpreting any media."""
    props, prior = incoming["props"], home["props"]
    created = prior.get("creationTime")
    if isinstance(created, dict):
        created = created.get("i64")
    if props["projectID"] != prior["projectID"]:
        ids = {f"t{ident(n)}" for n in incoming["children"] if n["type"] == "TRACK"}
        require(Path(props["projectID"]) == edit.resolve()
                and edit.name == "Session.tracktionedit"
                and base.resolve() == edit.resolve().with_name("base.json")
                and created is not None and props.get("creationTime") == str(created)
                and ids == set(saved["tracks"]), "Different projectID or XML checkout identity")
    elif created is not None:
        require(props.get("creationTime") == str(created), "Different XML creation time")
    timing = {n["type"]: n for n in home["children"] if n.get("type") in TIMING}
    originals = {ident(c): c for c in old["children"] if c["type"] in CLIPS}
    for index, node in enumerate(incoming["children"]):
        if node["type"] in TIMING:
            incoming["children"][index] = _restore(node, timing.get(node["type"]))
        if node["type"] != "TRACK" or ident(node) != ident(old):
            continue
        for pos, item in enumerate(node["children"]):
            if item["type"] in CLIPS:
                original = originals.get(ident(item))
                require(not original or original["type"] == item["type"], "Clip type changed")
                node["children"][pos] = _restore(item, original)
