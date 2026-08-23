# -*- coding: utf-8 -*-

# src/library/svg_sanitizer.py

"""SVG sanitising and metadata extraction for Plant Factory exports.

What it is:
    Functions that parse an exported SVG, remove active content, normalise the
    canvas layers, extract the embedded animation contract and configuration
    snapshot, and collect every element that carries HMI data attributes.

Why it is needed:
    The HMI renders third-party SVG inline in the DOM.  Scripts, event
    handler attributes and foreign objects must never reach the browser.  The
    Plant Factory canvas save keeps a view transform on the layers and lacks a
    ``viewBox``; both break overlay placement and must be normalised once.

How it works:
    ``xml.dom.minidom`` keeps namespace prefixes intact, so the document is
    re-serialised without surprises.  Extraction returns plain dictionaries;
    nothing here depends on the rest of the application.
"""


# =============================================================================
# MODULE IMPORTS
# =============================================================================

import html
import re

from xml.dom import minidom


# =============================================================================
# CONSTANTS
# =============================================================================

FORBIDDEN_TAGS = ("script", "foreignObject", "iframe", "object", "embed", "audio", "video")
LAYER_IDS_WITH_VIEW_TRANSFORM = ("elements-layer", "connections-layer")
REMOVED_IDS = ("grid-background",)
SNAPSHOT_OPEN = "<plantfactory:snapshot"
SNAPSHOT_CLOSE = "</plantfactory:snapshot>"
DATA_ATTRIBUTE_PREFIXES = ("data-hmi-", "data-sensor-id", "data-actuator-id",
                           "data-device-id", "data-controller-id", "data-bus-type",
                           "data-address", "data-function-type", "data-module-type",
                           "data-alias", "data-runtime-state", "data-template-id",
                           "data-standard", "data-pf-", "data-afc-", "data-entity-tag",
                           "data-symbol-type")


# =============================================================================
# PARSING HELPERS
# =============================================================================

def parse_svg(text):
    return minidom.parseString(text.encode("utf-8") if isinstance(text, str) else text)


def _iter_elements(node):
    stack = [node]
    while stack:
        current = stack.pop()
        for child in list(current.childNodes):
            if child.nodeType == child.ELEMENT_NODE:
                yield child
                stack.append(child)


def _local_name(element):
    name = element.tagName
    return name.split(":", 1)[1] if ":" in name else name


def _element_attributes(element):
    result = {}
    if element.attributes is None:
        return result
    for index in range(element.attributes.length):
        attribute = element.attributes.item(index)
        result[attribute.name] = attribute.value
    return result


def _text_of(element):
    parts = []
    for child in element.childNodes:
        if child.nodeType in (child.TEXT_NODE, child.CDATA_SECTION_NODE):
            parts.append(child.data)
    return "".join(parts)


# =============================================================================
# SANITISING
# =============================================================================

def _strip_active_content(document):
    removed = 0
    for element in list(_iter_elements(document)):
        if _local_name(element) in FORBIDDEN_TAGS:
            element.parentNode.removeChild(element)
            removed += 1
            continue
        for name, value in list(_element_attributes(element).items()):
            lowered = name.lower()
            if lowered.startswith("on"):
                element.removeAttribute(name)
                removed += 1
            elif lowered in ("href", "xlink:href") and str(value).strip().lower().startswith("javascript:"):
                element.removeAttribute(name)
                removed += 1
            elif lowered == "style" and "expression(" in str(value).lower():
                element.removeAttribute(name)
                removed += 1
    return removed


def _normalise_layers(document):
    """Remove the editor view transform and grid artefacts from canvas saves."""
    changed = []
    for element in list(_iter_elements(document)):
        identifier = element.getAttribute("id") if element.hasAttribute("id") else ""
        if identifier in REMOVED_IDS:
            element.parentNode.removeChild(element)
            changed.append("removed:" + identifier)
            continue
        if identifier in LAYER_IDS_WITH_VIEW_TRANSFORM and element.hasAttribute("transform"):
            element.removeAttribute("transform")
            changed.append("transform-stripped:" + identifier)
        if element.hasAttribute("style") and "cursor" in element.getAttribute("style"):
            cleaned = re.sub(r"cursor\s*:\s*[^;]+;?", "", element.getAttribute("style")).strip()
            if cleaned:
                element.setAttribute("style", cleaned)
            else:
                element.removeAttribute("style")
    return changed


def _parse_length(value):
    try:
        return float(re.sub(r"[^0-9.+-]", "", str(value)))
    except ValueError:
        return None


def _ensure_view_box(root):
    if root.hasAttribute("viewBox"):
        parts = root.getAttribute("viewBox").replace(",", " ").split()
        try:
            return [float(part) for part in parts][:4], False
        except ValueError:
            pass
    width = _parse_length(root.getAttribute("width")) if root.hasAttribute("width") else None
    height = _parse_length(root.getAttribute("height")) if root.hasAttribute("height") else None
    box = [0.0, 0.0, width or 1000.0, height or 600.0]
    root.setAttribute("viewBox", " ".join(str(int(v)) if float(v).is_integer() else str(v) for v in box))
    return box, True


# =============================================================================
# EXTRACTION
# =============================================================================

def _extract_snapshot_text(raw):
    start = raw.find(SNAPSHOT_OPEN)
    if start < 0:
        return None, raw
    tag_end = raw.find(">", start)
    end = raw.find(SNAPSHOT_CLOSE, tag_end)
    if tag_end < 0 or end < 0:
        return None, raw
    payload = raw[tag_end + 1:end].strip()
    if payload.startswith("<![CDATA["):
        payload = payload[len("<![CDATA["):]
        if payload.endswith("]]>"):
            payload = payload[:-3]
    else:
        payload = html.unescape(payload)
    return payload.strip(), raw[:start] + raw[end + len(SNAPSHOT_CLOSE):]


def _extract_metadata(document):
    animations_text = None
    snapshot_text = None
    for element in list(_iter_elements(document)):
        if _local_name(element) != "metadata":
            continue
        raw = _text_of(element)
        snapshot_candidate, remainder = _extract_snapshot_text(raw)
        if snapshot_candidate is None:
            serialised = element.toxml()
            snapshot_candidate, _unused = _extract_snapshot_text(serialised)
        if snapshot_candidate and snapshot_text is None:
            snapshot_text = snapshot_candidate
        identifier = element.getAttribute("id") if element.hasAttribute("id") else ""
        schema = element.getAttribute("data-schema") if element.hasAttribute("data-schema") else ""
        if identifier == "pf-svg-event-animations" or schema == "plant-factory.svg-event-animation":
            animations_text = remainder.strip()
            if animations_text.startswith("<![CDATA["):
                animations_text = animations_text[len("<![CDATA["):].rstrip("]>").strip()
    return animations_text, snapshot_text


def _collect_elements(document):
    """Collect ids and HMI-relevant data attributes per element."""
    elements = []
    identifiers = []
    for element in _iter_elements(document):
        attributes = _element_attributes(element)
        identifier = attributes.get("id")
        if identifier:
            identifiers.append(identifier)
        data = {}
        for name, value in attributes.items():
            if any(name.startswith(prefix) for prefix in DATA_ATTRIBUTE_PREFIXES):
                data[name] = value
        role = attributes.get("role", "")
        classes = attributes.get("class", "")
        # Interactive = an SVG button addressed to AFC (data-afc-action / role button / afc-button
        # class).  PF widgets (data-hmi-ui-widget-type) are interactive through their bindings.
        interactive = bool(data.get("data-afc-action") or role == "button" or "afc-button" in classes)
        if identifier and (data or interactive or "svg-element" in classes):
            elements.append({
                "id": identifier,
                "tag": _local_name(element),
                "classes": classes.split() if classes else [],
                "role": role,
                "data": data,
                "interactive": interactive,
            })
    return identifiers, elements


# =============================================================================
# PUBLIC INTERFACE
# =============================================================================

def sanitize_svg(text):
    """Sanitise ``text`` and return ``{svg, view_box, ids, elements, ...}``."""
    document = parse_svg(text)
    root = document.documentElement
    if _local_name(root) != "svg":
        raise ValueError("document root is not an <svg> element")
    removed_active = _strip_active_content(document)
    layer_changes = _normalise_layers(document)
    animations_text, snapshot_text = _extract_metadata(document)
    view_box, view_box_added = _ensure_view_box(root)
    for name in ("width", "height"):
        if root.hasAttribute(name) and view_box_added is False and "%" not in root.getAttribute(name):
            # Keep intrinsic size information available as data attributes only.
            root.setAttribute("data-afc-" + name, root.getAttribute(name))
        if root.hasAttribute(name):
            root.removeAttribute(name)
    root.setAttribute("preserveAspectRatio", "xMidYMid meet")
    identifiers, elements = _collect_elements(document)
    serialised = root.toxml()
    return {
        "svg": serialised,
        "view_box": view_box,
        "view_box_added": view_box_added,
        "ids": identifiers,
        "elements": elements,
        "animations_text": animations_text,
        "snapshot_text": snapshot_text,
        "removed_active_content": removed_active,
        "layer_changes": layer_changes,
        "root_attributes": _element_attributes(root),
    }
