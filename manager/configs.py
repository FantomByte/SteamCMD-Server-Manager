"""Reading, checking and safely writing the config files a definition describes."""
import base64
import copy
import datetime
import glob
import hashlib
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

NO_WINDOW = 0x08000000


class ConfigError(Exception):
    pass


def _find_key(node, key):
    """Games sometimes change a key's case between versions (IslandId / islandId)."""
    if key in node:
        return key
    for k in node:
        if k.lower() == key.lower():
            return k
    return None


def _pick(items, key):
    """In a list, the index of the entry a key like {"name": "Admin"} picks, or None."""
    try:
        want = json.loads(key)
    except (TypeError, ValueError):
        return None
    if not isinstance(want, dict):
        return None
    return next((i for i, x in enumerate(items)
                 if isinstance(x, dict) and all(x.get(k) == v for k, v in want.items())), None)


def get_path(data, path):
    for key in path:
        if isinstance(data, list):
            key = _pick(data, key)
        elif isinstance(data, dict):
            key = _find_key(data, key)
        else:
            return None
        if key is None:
            return None
        data = data[key]
    return data


def set_path(data, path, value):
    for key in path[:-1]:
        if isinstance(data, list):
            real = _pick(data, key)
            if real is None:
                raise ConfigError(f"The file has no entry {key}, so it can't be changed here.")
        else:
            real = _find_key(data, key)
            if real is None:
                data[key] = {}
                real = key
        data = data[real]
    data[_find_key(data, path[-1]) or path[-1]] = value


def leaves(node, prefix=()):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from leaves(v, prefix + (k,))
    elif isinstance(node, (str, int, float, bool)):
        yield prefix, node


def read_json(path):
    with open(path, "rb") as f:
        raw = f.read()
    try:
        return json.loads(raw.decode("utf-8-sig")), raw
    except ValueError as e:
        raise ConfigError(f"{os.path.basename(path)} isn't valid JSON: {e}")


def encode_json(data, original):
    """Serialise in the same style (BOM, line endings, indent) as the original bytes."""
    indent = "\t" if b"\n\t" in original else 4
    text = json.dumps(data, indent=indent, ensure_ascii=False) + "\n"
    if b"\r\n" in original:
        text = text.replace("\n", "\r\n")
    bom = b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b""
    return bom + text.encode("utf-8")


def _ini_text(raw):
    for bom, enc in ((b"\xff\xfe", "utf-16-le"), (b"\xef\xbb\xbf", "utf-8")):
        if raw.startswith(bom):
            return raw[len(bom):].decode(enc), enc, bom
    try:
        return raw.decode("utf-8"), "utf-8", b""
    except UnicodeDecodeError:
        return raw.decode("mbcs"), "mbcs", b""


def _ini_lines(lines):
    """Yields (index, section, key, value) for every Key=Value line."""
    section = ""
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1]
        elif s and s[0] not in ";#" and "=" in s:
            key, value = s.split("=", 1)
            yield i, section, key.strip(), value.strip()


def _ini_typed(value):
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    if re.fullmatch(r"-?\d+\.\d*", value):
        return float(value)
    return value


def read_ini(path, typed=True):
    """{section: {key: value}}. Keys that repeat (Unreal's lists) become Python lists."""
    with open(path, "rb") as f:
        raw = f.read()
    data = {}
    for _, section, key, value in _ini_lines(_ini_text(raw)[0].splitlines()):
        values = data.setdefault(section, {})
        if key in values:
            old = values[key]
            values[key] = (old if isinstance(old, list) else [old]) + [value]
        else:
            values[key] = _ini_typed(value) if typed else value
    return data, raw


def edit_ini(raw, changes):
    """Changes only the lines concerned; comments, order and everything else stay as they are."""
    text, enc, bom = _ini_text(raw)
    newline = "\r\n" if "\r\n" in text or "\n" not in text else "\n"
    lines = text.splitlines()
    for (section, key), value in changes:
        new = f"{key}={value}"
        found = [i for i, s, k, _ in _ini_lines(lines) if (s.lower(), k.lower()) == (section.lower(), key.lower())]
        if len(found) > 1:
            raise ConfigError(f"{key} appears more than once in [{section}], so it can't be changed here.")
        if found:
            lines[found[0]] = new
            continue
        if not section:
            # A file without sections. Example files often have the setting commented out, so put it there.
            hint = [i for i, line in enumerate(lines) if re.match(rf"\s*[#;]\s*{re.escape(key)}\s*=", line, re.I)]
            lines.insert(hint[0] + 1 if hint else len(lines), new)
            continue
        heads = [i for i, line in enumerate(lines) if line.strip().lower() == f"[{section}]".lower()]
        if heads:
            lines.insert(heads[0] + 1, new)
        else:
            while lines and not lines[-1].strip():
                lines.pop()
            lines += ([""] if lines else []) + [f"[{section}]", new]
    return bom + (newline.join(lines) + newline).encode(enc)


def _unescape(value):
    """Text from a Java .properties file, where \\: is a colon and \\u00a7 a section sign."""
    if not isinstance(value, str):
        return value
    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)", lambda m: chr(int(m[1][1:], 16)) if len(m[1]) == 5 else
                  {"n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]), value)


def _escape_java(value):
    units = value.replace("\\", "\\\\").replace("\n", "\\n").encode("utf-16-be", "surrogatepass")
    codes = [int.from_bytes(units[i:i + 2], "big") for i in range(0, len(units), 2)]
    return "".join(chr(c) if 32 <= c < 127 else f"\\u{c:04X}" for c in codes)


def _read_java(path):
    data, raw = read_ini(path, False)
    return {s: {k: _unescape(v) for k, v in values.items()} for s, values in data.items()}, raw


JVM_MEMORY = re.compile(r"(?<!\S)-(Xm[xs])(\d+[KMG]?)(?!\S)", re.I)
JVM_COMMENT = re.compile(r"\s*(#|::|rem\b|@?echo\b)", re.I)


def read_jvm_memory(path):
    """{"Xmx": "8G", "Xms": "4G"} from a file of Java options or a start script."""
    with open(path, "rb") as f:
        raw = f.read()
    lines = [line for line in raw.decode("utf-8", "replace").splitlines() if not JVM_COMMENT.match(line)]
    return {m[1].capitalize(): m[2] for line in lines for m in JVM_MEMORY.finditer(line)}, raw


def edit_jvm_memory(raw, changes):
    lines, wanted = raw.decode("utf-8", "surrogateescape").splitlines(keepends=True), {p[-1]: v for p, v in changes}
    for key, value in wanted.items():
        pattern, done = re.compile(rf"(?<!\S)-{key}\d+[KMG]?(?!\S)", re.I), False
        for i, line in enumerate(lines):
            if not JVM_COMMENT.match(line) and pattern.search(line):
                lines[i], done = pattern.sub(f"-{key}{value}", line), True
        if not done:  # next to the other one, which is there or the app wouldn't show this
            for i, line in enumerate(lines):
                m = not JVM_COMMENT.match(line) and JVM_MEMORY.search(line)
                if m:
                    lines[i] = line[:m.end()] + f" -{key}{value}" + line[m.end():]
                    break
            else:
                raise ConfigError("Couldn't find where the memory is set.")
    return "".join(lines).encode("utf-8", "surrogateescape")


def _split_options(text):
    """Splits (A=1,B="x,y",C=(p,q)) at its top-level commas."""
    if not (text.startswith("(") and text.endswith(")")):
        raise ConfigError("The settings line isn't in the form (Name=Value,...).")
    parts, start, depth, quoted = [], 1, 0, False
    for i in range(1, len(text) - 1):
        c = text[i]
        if c == '"':
            quoted = not quoted
        elif quoted:
            continue
        elif c in "()":
            depth += 1 if c == "(" else -1
            if depth < 0:
                break
        elif c == "," and not depth:
            parts.append(text[start:i])
            start = i + 1
    if quoted or depth:
        raise ConfigError("The settings line has a quote or bracket that isn't closed.")
    parts.append(text[start:-1])
    parts = [p for p in parts if p.strip()]
    if any("=" not in p for p in parts):
        raise ConfigError("The settings line has an entry without a value.")
    return parts


def _option(part):
    key, value = part.split("=", 1)
    return key.strip(), value.strip()


def _option_typed(value):
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else _ini_typed(value)


def read_options(path):
    """An INI file where one value holds many settings, as Palworld's OptionSettings=(...) does."""
    data, raw = read_ini(path)
    for values in data.values():
        for key, value in values.items():
            if isinstance(value, str) and value.startswith("("):
                values[key] = {k: _option_typed(v) for k, v in map(_option, _split_options(value))}
    return data, raw


def _raw_options(raw, section, name):
    """(line number, line, entries), or None if the file has no such line."""
    lines = _ini_text(raw)[0].splitlines()
    for i, s, k, value in _ini_lines(lines):
        if (s.lower(), k.lower()) == (section.lower(), name.lower()):
            return i, lines, _split_options(value)
    return None


def _encode_option(value, example):
    """Writes a value the way the game wrote the old one: quoted, 1.000000, or plain."""
    if isinstance(value, bool):
        return str(value)
    if example.startswith('"') or (not example and isinstance(value, str)):
        if re.search(r'["\\\r\n]', value):
            raise ConfigError('Text settings can\'t contain " or \\.')
        return f'"{value}"'
    if isinstance(value, (int, float)) and re.fullmatch(r"-?\d+\.\d*", example):
        return f"{value:.6f}"
    return str(value)


def edit_options(raw, changes, defaults_raw=b""):
    """Changes only the named entries. defaults_raw shows how to write ones the file doesn't have."""
    section, name = changes[0][0][:2]
    found, default = _raw_options(raw, section, name), _raw_options(defaults_raw, section, name)
    parts = list(found[2]) if found else []
    examples = {k.lower(): v for k, v in map(_option, default[2] if default else [])}
    for (_, _, key), value in changes:
        at = next((i for i, p in enumerate(parts) if _option(p)[0].lower() == key.lower()), None)
        example = _option(parts[at])[1] if at is not None else None
        new = f"{key}={_encode_option(value, examples.get(key.lower(), '') if example is None else example)}"
        if at is None:
            parts.append(new)
        else:
            parts[at] = new
    text = "(" + ",".join(parts) + ")"
    if len(_split_options(text)) != len(parts):
        raise ConfigError("One of the new values has a comma or bracket the game would misread.")
    return edit_ini(raw, [((section, name), text)])


XML_PROPERTY = re.compile(r"""<property\s+name\s*=\s*(["'])(.*?)\1(\s+value\s*=\s*)(["'])(.*?)\4""", re.S)


def _xml_properties(text):
    """{lower-case name: match}. Commented-out properties don't count."""
    visible = re.sub(r"<!--.*?-->", lambda m: " " * len(m.group()), text, flags=re.S)
    found = {}
    for m in XML_PROPERTY.finditer(visible):
        if m.group(2).lower() in found:
            raise ConfigError(f"{m.group(2)} appears more than once in the file.")
        found[m.group(2).lower()] = m
    return found


def _parse_xml_properties(raw, name):
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ConfigError(f"{name} isn't valid XML: {e}")
    return {p.get("name"): p.get("value", "") for p in root.iter("property") if p.get("name")}


def read_xml_properties(path):
    """<property name="Port" value="1"/> lines, as 7 Days to Die uses. Every value is text."""
    with open(path, "rb") as f:
        raw = f.read()
    return _parse_xml_properties(raw, os.path.basename(path)), raw


def _as_text(value):
    return str(value).lower() if isinstance(value, bool) else str(value)


def edit_xml_properties(raw, changes):
    """Changes only the values concerned; comments and layout stay as they are."""
    text, enc, bom = _ini_text(raw)
    want = _parse_xml_properties(raw, "The file")
    for (key,), value in changes:
        value = _as_text(value)
        if re.search(r"[\x00-\x1f]", value):
            raise ConfigError(f"{key} can't contain line breaks or tabs.")
        safe = escape(value, {'"': "&quot;"})
        m = _xml_properties(text).get(key.lower())
        if m:
            key = m.group(2)
            text = text[:m.start(4)] + f'"{safe}"' + text[m.end():]
        else:
            at = text.rfind("</")
            newline = "\r\n" if "\r\n" in text else "\n"
            text = text[:at] + f'\t<property name="{key}" value="{safe}"/>{newline}' + text[at:]
        want[key] = value
    out = bom + text.encode(enc)
    if _parse_xml_properties(out, "The new file") != want:
        raise ConfigError("The file is laid out in a way this app can't change safely.")
    return out


PS_STRING = r"""(?:"(?:[^"`]|`.|"")*"|'(?:[^']|'')*')"""


def _script_list(text, variable):
    """The match whose group 1 is the inside of  $variable = @("...", "...")  in a PowerShell script."""
    found = list(re.finditer(rf"^[ \t]*\${re.escape(variable)}\s*=\s*@\(((?:\s*{PS_STRING}\s*,?)*)\s*\)", text,
                             re.M | re.I))
    if len(found) != 1:
        raise ConfigError(f"The script doesn't have exactly one ${variable} = @(...) list of quoted texts.")
    return found[0]


def _script_entries(inside):
    """[(entry as written, its words as the program receives them)]"""
    out = []
    for written in re.findall(PS_STRING, inside):
        body = written[1:-1]
        body = body.replace("''", "'") if written[0] == "'" else re.sub(r'`(.)|"(")', r"\1\2", body)
        out.append((written, [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', body)]))
    return out


def _script_options(entries):
    """{lower-case option: (value, [entry numbers])} for -option value pairs."""
    words = [(i, w) for i, (_, ws) in enumerate(entries) for w in ws]
    is_option = lambda w: re.match(r"-[A-Za-z]", w)
    found = {}
    for n, (i, w) in enumerate(words):
        if not is_option(w):
            continue
        key, after = w[1:].lower(), words[n + 1] if n + 1 < len(words) else None
        if key in found:
            raise ConfigError(f"-{key} appears more than once in the script.")
        has_value = after and not is_option(after[1])
        found[key] = (after[1] if has_value else "", sorted({i, after[0]} if has_value else {i}))
    return found


def read_script_options(path, variable):
    """Server options kept in a PowerShell start script. Every value is text."""
    with open(path, "rb") as f:
        raw = f.read()
    options = _script_options(_script_entries(_script_list(_ini_text(raw)[0], variable).group(1)))
    return {k: v for k, (v, _) in options.items()}, raw


def edit_script_options(raw, changes, variable, omit):
    """Rewrites only the options concerned. An empty value, or the one in omit, takes the option out."""
    text, enc, bom = _ini_text(raw)
    m = _script_list(text, variable)
    entries = _script_entries(m.group(1))
    want = {k: v for k, (v, _) in _script_options(entries).items()}
    for (key,), value in changes:
        key, remove = key.lower(), str(value) in ("", omit.get(key.lower()))
        value = _as_text(value)
        if not re.fullmatch(r"[ !#-~]*", value) or value.endswith("\\") or re.match(r"-[A-Za-z]", value):
            raise ConfigError(f'-{key} can only have plain English letters, digits and symbols. It can\'t contain ", '
                              "start with - or end with \\.")
        options = _script_options(entries)
        mine = options.get(key, ("", []))[1]
        if any(set(mine) & set(at) for other, (_, at) in options.items() if other != key):
            raise ConfigError(f"-{key} shares its quotes with another option in the script, so change it there.")
        at = mine[0] if mine else len(entries)
        entries = [e for i, e in enumerate(entries) if i not in mine]
        if remove:
            want.pop(key, None)
            continue
        line = f'-{key} "{value}"' if " " in value else f"-{key} {value}"
        entries.insert(at, ("'" + line.replace("'", "''") + "'", [f"-{key}", value]))
        want[key] = value
    text = text[:m.start(1)] + ", ".join(e for e, _ in entries) + text[m.end(1):]
    again = _script_options(_script_entries(_script_list(text, variable).group(1)))
    if {k: v for k, (v, _) in again.items()} != want:
        raise ConfigError("The script is written in a way this app can't change safely.")
    return bom + text.encode(enc)


XML_TAG = re.compile(r"""<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<(/?)([\w:.-]+)((?:\s+[\w:.-]+\s*=\s*(?:"[^"]*"|'[^']*'))*)\s*(/?)>""",
                     re.S)


class _Element:
    def __init__(self, name, attributes, start, inside):
        self.name, self.attributes, self.start, self.inside = name, attributes, start, inside
        self.inside_end = self.end = None
        self.children = []


def _xml_tree(text):
    """Where each element is in the text, which Python's own XML parser doesn't say."""
    top = _Element("", "", 0, 0)
    stack = [top]
    for m in XML_TAG.finditer(text):
        closing, name, attributes, empty = m.groups()
        if not name:
            continue
        if closing:
            node = stack.pop()
            if node.name != name:
                raise ConfigError("The file is laid out in a way this app can't change safely.")
            node.inside_end, node.end = m.start(), m.end()
            continue
        node = _Element(name, attributes, m.start(), m.end())
        stack[-1].children.append(node)
        if empty:
            node.inside_end = node.end = m.end()
        else:
            stack.append(node)
    return top.children[0]


def _xml_data(node, lists, path=()):
    """Nested dicts of text. A list the definition names becomes "a, b"; other repeats are Python lists."""
    if path in lists:
        return ", ".join((c.text or "").strip() for c in node)
    if not len(node):
        return node.text or ""
    data = {}
    for child in node:
        value = _xml_data(child, lists, path + (child.tag,))
        if child.tag in data:
            old = data[child.tag]
            value = (old if isinstance(old, list) else [old]) + [value]
        data[child.tag] = value
    return data


def _parse_xml_elements(raw, name, lists):
    try:
        data = _xml_data(ET.fromstring(raw), lists)
    except ET.ParseError as e:
        raise ConfigError(f"{name} isn't valid XML: {e}")
    return data if isinstance(data, dict) else {}


def edit_xml_elements(raw, changes, lists):
    """Changes only the <Name>value</Name> elements concerned. Missing ones are added."""
    text, enc, bom = _ini_text(raw)
    newline = "\r\n" if "\r\n" in text else "\n"
    want = _parse_xml_elements(raw, "The file", lists)
    for path, value in changes:
        value, path = _as_text(value), tuple(path)
        if re.search(r"[\x00-\x1f]", value):
            raise ConfigError(f"{path[-1]} can't contain line breaks or tabs.")
        inside = escape(value)
        if path in lists:
            items = [i for i in re.split(r"[\s,]+", value) if i]
            value = ", ".join(items)
            inside = "".join(f"<{lists[path]}>{escape(i)}</{lists[path]}>" for i in items)
        node, missing = _xml_tree(text), list(path)
        while missing:
            found = [c for c in node.children if c.name.lower() == missing[0].lower()]
            if len(found) > 1:
                raise ConfigError(f"{missing[0]} appears more than once, so it can't be changed here.")
            if not found:
                break
            node = found[0]
            missing.pop(0)
        if missing:
            for key in reversed(missing):
                inside = f"<{key}>{inside}</{key}>"
            if node.inside_end == node.end:
                new = f"<{node.name}{node.attributes}>{inside}</{node.name}>"
                text = text[:node.start] + new + text[node.end:]
            else:
                # Before the line break in front of the closing tag, so the new line lines up with the others.
                at = node.inside + len(text[node.inside:node.inside_end].rstrip())
                indent = re.search(r"[ \t]*$", text[:node.children[-1].start]).group() if node.children else "  "
                text = text[:at] + newline + indent + inside + (text[at:] if at < node.inside_end else newline + text[at:])
        else:
            attributes = re.sub(r"""\s+[\w]+:nil\s*=\s*(?:"[^"]*"|'[^']*')""", "", node.attributes)
            new = f"<{node.name}{attributes}>{inside}</{node.name}>" if inside else f"<{node.name}{attributes} />"
            text = text[:node.start] + new + text[node.end:]
        set_path(want, path, value)
    out = bom + text.encode(enc)
    if _parse_xml_elements(out, "The new file", lists) != want:
        raise ConfigError("The file is laid out in a way this app can't change safely.")
    return out


BATCH_WORD = re.compile(r'(?:"[^"\r\n]*"|[^\s"^&|<>])+')


class _BatchOption:
    def __init__(self, key, value, start, end, value_start=None):
        self.key, self.value, self.start, self.end, self.value_start = key, value, start, end, value_start


def _batch_options(text, spec):
    """(where the program's name ends, its options in order, where the last word ends) in a .bat file."""
    program = spec["program"].lower()
    found = []
    for m in re.finditer(r'^[ \t]*@?(?:start[ \t]+(?:"[^"\r\n]*"[ \t]+)?(?:/\w+[ \t]+)*)?("[^"\r\n]*"|[^\s"]+)', text,
                         re.M | re.I):
        name = re.split(r"[\\/]", m.group(1).strip('"'))[-1].lower()
        if name in (program, program + ".exe"):
            found.append(m.end())
    if len(found) != 1:
        raise ConfigError(f"The script doesn't have exactly one line that runs {spec['program']}.")
    pos, words = found[0], []
    while True:
        pos += re.match(r"(?:[ \t]|\^\r?\n)*", text[pos:]).end()
        m = BATCH_WORD.match(text, pos)
        if not m:
            break
        words.append(m)
        pos = m.end()
    if text[pos:pos + 1] in ("^", '"'):
        raise ConfigError("The script's command line has a ^ or quote this app can't follow.")
    plain = lambda s: s.replace('"', "").replace("%%", "%")
    is_option = lambda w: re.match(r'--?[A-Za-z]', w.group())
    options, i = [], 0
    while i < len(words):
        w = words[i]
        i += 1
        if not is_option(w):
            continue
        key, equals, value = w.group().lstrip("-").partition("=")
        if equals:
            options.append(_BatchOption(key.lower(), plain(value), w.start(), w.end(), w.end() - len(value)))
            continue
        key, last = key.lower(), w
        # -modifier raids none  is an option called "modifier raids";  -setkey nomap  is a switch.
        if key in spec.get("two_words", []) + spec.get("switches", []) and i < len(words) and not is_option(words[i]):
            last = words[i]
            key_word, i = key, i + 1
            key += " " + plain(last.group()).lower()
            if key_word in spec.get("switches", []):
                options.append(_BatchOption(key, True, w.start(), last.end()))
                continue
        if i < len(words) and not is_option(words[i]):
            last = words[i]
            i += 1
            options.append(_BatchOption(key, plain(last.group()), w.start(), last.end(), last.start()))
        else:
            options.append(_BatchOption(key, True, w.start(), last.end()))
    keys = [o.key for o in options]
    for k in keys:
        if keys.count(k) > 1:
            raise ConfigError(f"-{k} appears more than once in the script.")
    return found[0], options, words[-1].end() if words else found[0]


def read_batch_options(path, spec):
    """Options on the command line in a .bat file. Values are text, or True for a switch."""
    with open(path, "rb") as f:
        raw = f.read()
    return {o.key: o.value for o in _batch_options(_ini_text(raw)[0], spec)[1]}, raw


def edit_batch_options(raw, changes, spec, omit):
    """Changes only the options concerned. False, an empty value or the one in omit takes the option out."""
    text, enc, bom = _ini_text(raw)
    want = {o.key: o.value for o in _batch_options(text, spec)[1]}
    for (name,), value in changes:
        key = name.lower()
        begin, options, end = _batch_options(text, spec)
        at = next((i for i, o in enumerate(options) if o.key == key), None)
        old = options[at] if at is not None else None
        if value is False or str(value) in ("", omit.get(key)):
            if old:
                # From the end of the word before, so a ^ line break in front goes too.
                before = text[:old.start]
                before = before[:len(before) - len(re.search(r"(?:[ \t]|\^\r?\n)*$", before).group())]
                text = before + text[old.end:]
            want.pop(key, None)
            continue
        want[key] = value if value is True else _as_text(value)
        dash = spec.get("dash", "-")
        if value is True:
            new = f"{dash}{name}"
        else:
            value = _as_text(value)
            bad = '"%!' if "enabledelayedexpansion" in text.lower() else '"%'
            if (not re.fullmatch(r"[ -~]*", value) or any(c in value for c in bad) or value.endswith("\\")
                    or re.match(r"-[A-Za-z]", value)):
                raise ConfigError(f"-{name} can only have plain English letters, digits and symbols. It can't contain "
                                  f"{' '.join(bad)}, start with - or end with \\.")
            quoted = not re.fullmatch(r"[\w.:/\\-]+", value)
            if old and old.value_start is not None:
                quoted = quoted or text[old.value_start] == '"'
                text = text[:old.value_start] + (f'"{value}"' if quoted else value) + text[old.end:]
                continue
            new = f"{dash}{name}{spec.get('separator', ' ')}" + (f'"{value}"' if quoted else value)
        if old:
            text = text[:old.start] + new + text[old.end:]
        else:
            where = begin if key in spec.get("first", []) else end
            text = text[:where] + " " + new + text[where:]
    if {o.key: o.value for o in _batch_options(text, spec)[1]} != want:
        raise ConfigError("The script is written in a way this app can't change safely.")
    return bom + text.encode(enc)


# Shown in place of a password the game only keeps in scrambled form.
KEPT = "\u2022" * 8


def _scramble(password):
    """(hash, salt) the way Space Engineers stores its server password."""
    salt = os.urandom(16)
    made = hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), salt, 10000, 20)
    return base64.b64encode(made).decode(), base64.b64encode(salt).decode()


def _typed(field, value):
    """Turns text from a file where everything is text into what the field's type needs."""
    if value is None or not isinstance(value, str):
        return value
    if field["type"] == "bool":
        return value.strip().lower() == ("1" if field.get("as_number") else "true")
    if field["type"] in ("int", "float"):
        try:
            return int(value) if field["type"] == "int" else float(value)
        except ValueError:
            raise ConfigError(f"{field['label']} is \"{value}\" in the file, which isn't a number.")
    # Some options can be written as a word or a number.
    return next((v for word, v in field.get("names", {}).items() if word.lower() == value.lower()), value)


def atomic_write(path, content):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    # Some people mark a settings file read-only so the game can't reset it. Keep it that way.
    locked = os.path.exists(path) and not os.stat(path).st_mode & stat.S_IWRITE
    if locked:
        os.chmod(path, stat.S_IWRITE)
    try:
        os.replace(tmp, path)
    finally:
        if locked:
            os.chmod(path, stat.S_IREAD)


def make_backup(paths, backup_root, label):
    """Copy files to a timestamped folder. Returns [(original, copy)]."""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
    folder = os.path.join(backup_root, f"{stamp}_{label}")
    os.makedirs(folder)
    pairs = []
    for p in paths:
        copy = os.path.join(folder, os.path.basename(p))
        shutil.copy2(p, copy)
        pairs.append((p, copy))
    return pairs


def _version_key(path):
    return [tuple(int(n) for n in re.findall(r"\d+", part)) for part in path.split(os.sep)]


class ConfigFile:
    """One entry of a definition's "configs" list."""

    def __init__(self, spec, install_dir, backup_root):
        self.spec = spec
        self.id = spec["id"]
        self.title = spec["title"]
        self.install_dir = install_dir
        self.backup_root = backup_root
        self.root = spec.get("root", [])
        self.format = spec.get("format", "json")
        self.read = {"json": read_json, "ini": _read_java if spec.get("java_escapes") else lambda path: read_ini(path, not spec.get("as_text")),
                     "jvm_memory": read_jvm_memory,
                     "unreal_options": read_options,
                     "xml_properties": read_xml_properties,
                     "script_options": lambda path: read_script_options(path, spec["variable"]),
                     "batch_options": lambda path: read_batch_options(path, spec),
                     "xml_elements": self._read_xml_elements}[self.format]
        # Some games keep every value as text, even in a JSON file.
        self.all_text = spec.get("as_text") or self.format in ("xml_properties", "script_options", "batch_options",
                                                               "xml_elements", "jvm_memory")
        self.fields = []
        for section in spec["sections"]:
            for f in section["fields"]:
                if "path" not in f:
                    f["path"] = self.root + [f["key"]]
                f.setdefault("id", f["path"][-1])
                self.fields.append(f)
        self.lists = {tuple(f["path"]): f["list_of"] for f in self.fields if "list_of" in f}

    def _read_xml_elements(self, path):
        with open(path, "rb") as f:
            raw = f.read()
        return _parse_xml_elements(raw, os.path.basename(path), self.lists), raw

    def _read_or_new(self, path):
        """The file, or what it would start out as if it doesn't exist yet."""
        if "create" not in self.spec or os.path.exists(path):
            return self.read(path)
        start = self.spec["create"]
        if isinstance(start, list):
            raw = "\r\n".join(start).replace("{install_dir}", escape(self.install_dir)).encode("utf-8")
            return _parse_xml_elements(raw, "The new file", self.lists), raw
        data = copy.deepcopy(start)
        for key, pattern in self.spec.get("create_from_newest", {}).items():
            folders = [p for p in glob.glob(os.path.join(glob.escape(self.install_dir), pattern)) if os.path.isdir(p)]
            if folders:
                data[key] = os.path.basename(max(folders, key=os.path.getmtime))
        return data, b""

    def is_new(self, path):
        """True if saving would create the file with something useful in it, even without any changes."""
        return bool(self.spec.get("create")) and bool(path) and not os.path.exists(path)

    def options(self, field):
        """[(value, label)] for a choice field, including ones that come from files or folders."""
        out = [tuple(o) for o in field.get("options", [])]
        source = field.get("options_from")
        if source:
            for p in sorted(glob.glob(os.path.join(glob.escape(self.install_dir), source["glob"]))):
                name = os.path.splitext(os.path.basename(p))[0] if os.path.isfile(p) else os.path.basename(p)
                out.append((p if source["value"] == "path" else name, name))
        return out

    def files(self):
        """Matching files. If a save exists under several game versions, only the newest counts."""
        if "path" in self.spec:
            p = os.path.join(self.install_dir, self.spec["path"])
            return [p] if os.path.isfile(p) or ("create" in self.spec and os.path.isdir(self.install_dir)) else []
        pattern = os.path.join(glob.escape(self.install_dir), self.spec["glob"])
        newest = {}
        for p in sorted(glob.glob(pattern), key=_version_key):
            newest[os.path.basename(os.path.dirname(p))] = p
        return list(newest.values())

    def choices(self):
        """[(value, label, file)] for picking one of several files, e.g. worlds."""
        out = []
        for p in self.files():
            try:
                data, _ = self.read(p)
            except (ConfigError, OSError):
                continue
            value = get_path(data, self.root + self.spec["file_value"])
            name = get_path(data, self.root + self.spec["file_label"])
            same = self.spec["file_value"] == self.spec["file_label"]
            out.append((value, (name or "Unnamed world") + ("" if same else f" ({str(value)[:8]})"), p))
        return out

    def load(self, path):
        """Returns ({field id: value}, [extra fields found in the file])."""
        data, _ = self._read_or_new(path)
        defaults = self._defaults()[0]
        for p, value in leaves(defaults):
            if get_path(data, p) is None:
                set_path(data, p, value)
        values = {f["id"]: get_path(data, f["path"]) for f in self.fields}
        if self.all_text:
            values = {f["id"]: _typed(f, values[f["id"]]) for f in self.fields}
        for f in self.fields:
            if f["type"] == "hashed":
                values[f["id"]] = KEPT if values[f["id"]] else ""
        return values, self._extra_fields(data)

    def notices(self, path):
        """Things worth knowing about the file that don't stop it being saved."""
        data, _ = self._read_or_new(path)
        defaults = self._defaults()[0]
        out = [self.spec["new_notice"]] if "new_notice" in self.spec and self.is_new(path) else []
        for n in self.spec.get("notices", []):
            value = get_path(data, self.root + [n["key"]])
            if value is None and "missing" in n:
                value = get_path(defaults, self.root + [n["key"]])
                value = n["missing"] if value is None else value
            if value is None or not re.search(n.get("pattern", ""), str(value)):
                continue
            newer = n.get("replaced_by")
            if newer and (get_path(data, self.root + [newer]) is not None
                          or get_path(defaults, self.root + [newer]) is None):
                continue
            out.append(n["text"])
        return out

    def _defaults(self):
        """(data, raw bytes) of the file where the game lists its default settings, if it has one."""
        name = self.spec.get("defaults_from")
        try:
            return self.read(os.path.join(self.install_dir, name)) if name else ({}, b"")
        except (ConfigError, OSError):
            return {}, b""

    def _extra_fields(self, data):
        """Settings in the file that the definition doesn't know, e.g. added by a game update."""
        known = {tuple(k.lower() for k in f["path"]) for f in self.fields}
        known |= {tuple(k.lower() for k in h) for h in self.spec.get("hidden", [])}
        known |= {tuple(k.lower() for k in p) for f in self.fields for p in f.get("also", [])}
        extra = []
        for path, value in leaves(data):
            if tuple(k.lower() for k in path) in known or path[-1].startswith("_comment"):
                continue
            if self.all_text and isinstance(value, str) and str(_ini_typed(value)).lower() == value.lower():
                value = _ini_typed(value)
            kind = ("bool" if isinstance(value, bool) else "int" if isinstance(value, int)
                    else "float" if isinstance(value, float) else "text")
            tag = re.search(r'"TagName":\s*"(?:WDS\.Parameter\.)?([^"]+)"', " ".join(path))
            extra.append({"id": "extra:" + "/".join(path), "path": list(path), "type": kind,
                          "label": tag.group(1) if tag else path[-1], "value": value})
        names = [e["label"] for e in extra]
        for e in extra:
            if names.count(e["label"]) > 1:
                e["label"] = " / ".join(e["path"][len(self.root):])
        return extra

    def problems(self, values):
        """Plain-language problems with a full set of values."""
        out = []
        for f in self.fields:
            v = values.get(f["id"])
            if v is None:
                continue
            if f.get("pattern") and not re.fullmatch(f["pattern"], str(v)):
                out.append(f["pattern_help"])
            if f["type"] == "hashed" and v != KEPT and KEPT[0] in v:
                out.append(f"To change {f['label'].lower()}, clear the box first, then type the new one.")
            if f["type"] == "ip" and v:
                try:
                    ipaddress.ip_address(v)
                except ValueError:
                    out.append(f"{f['label']} isn't a valid IP address.")
        for rule in self.spec.get("rules", []):
            if rule["type"] == "flag_matches_text":
                flag, text = bool(values.get(rule["flag"])), bool(values.get(rule["text"]))
                if text and not flag and "text_only" in rule:
                    out.append(rule["text_only"])
                if flag and not text:
                    out.append(rule["flag_only"])
            if rule["type"] == "opposites" and bool(values.get(rule["a"])) == bool(values.get(rule["b"])):
                out.append(rule["message"])
            if rule["type"] == "not_inside" and values.get(rule["text"]):
                if values[rule["text"]].lower() in (values.get(rule["other"]) or "").lower():
                    out.append(rule["message"])
            if rule["type"] == "ports_differ":
                used = [values.get(port) for on, port in rule["ports"] if values.get(on)]
                if len(set(used)) < len(used):
                    out.append(rule["message"])
        return out

    def save(self, path, changes):
        """changes: [(json path, value)]. Applied to the file as it is now, because the
        server may have rewritten it on shutdown. Anything that fails is rolled back."""
        # Some settings have to be repeated in several places to take effect.
        also = {tuple(f["path"]): f.get("also", []) for f in self.fields}
        changes = [(p, v) for path_, v in changes for p in [path_] + also.get(tuple(path_), [])]
        scrambled = {tuple(f["path"]): tuple(f["salt"]) for f in self.fields if f["type"] == "hashed"}
        for p, v in [c for c in changes if tuple(c[0]) in scrambled]:
            changes.remove((p, v))
            made = _scramble(v) if v else ("", "")
            changes += [(list(p), made[0]), (list(scrambled[tuple(p)]), made[1])]
        data, raw = self._read_or_new(path)
        existed = os.path.exists(path)
        if self.format == "ini":
            if self.all_text:
                numbers = {tuple(f["path"]) for f in self.fields if f.get("as_number")}
                changes = [(p, _as_text(int(v) if tuple(p) in numbers else v)) for p, v in changes]
            if self.spec.get("java_escapes"):
                changes = [(p, _escape_java(v)) for p, v in changes]
            content = edit_ini(raw, changes)
        elif self.format == "jvm_memory":
            content = edit_jvm_memory(raw, changes)
        elif self.format == "unreal_options":
            content = edit_options(raw, changes, self._defaults()[1])
        elif self.format == "xml_properties":
            content = edit_xml_properties(raw, changes)
        elif self.format == "script_options":
            omit = {f["key"].lower(): f["omit"] for f in self.fields if "omit" in f}
            content = edit_script_options(raw, changes, self.spec["variable"], omit)
        elif self.format == "batch_options":
            omit = {f["key"].lower(): f["omit"] for f in self.fields if "omit" in f}
            content = edit_batch_options(raw, changes, self.spec, omit)
        elif self.format == "xml_elements":
            content = edit_xml_elements(raw, changes, self.lists)
        else:
            for json_path, value in changes:
                set_path(data, json_path, _as_text(value) if self.all_text else value)
            content = encode_json(data, raw)
        folder = os.path.basename(os.path.dirname(path))
        related = []
        for pattern in self.spec.get("also_backup", []):
            related += glob.glob(os.path.join(glob.escape(self.install_dir),
                                              pattern.replace("{folder}", glob.escape(folder))))
        pairs = make_backup(([path] if existed else []) + related, self.backup_root, self.id) if existed or related else []
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            atomic_write(path, content)
            self._after_save(path)
        except Exception:
            for original, copy in pairs:
                with open(copy, "rb") as f:
                    atomic_write(original, f.read())
            if not existed and os.path.exists(path):
                os.remove(path)
            raise
        return os.path.dirname(pairs[0][1]) if pairs else None

    def _after_save(self, path):
        step = self.spec.get("after_save")
        if not step:
            return
        command = [c.replace("{file}", path) for c in step["command"]]
        command[0] = os.path.join(self.install_dir, command[0])
        r = subprocess.run(command, cwd=self.install_dir, stdin=subprocess.DEVNULL, timeout=120,
                           capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
        output = (r.stdout + r.stderr).strip()
        if r.returncode != 0 or step["success"] not in output:
            raise ConfigError(f"{os.path.basename(command[0])} failed, so your previous settings "
                              f"were put back.\n\n{output[-800:]}")


def read_script(path):
    """Returns text (with \\n newlines) and what's needed to write it back unchanged."""
    with open(path, "rb") as f:
        raw = f.read()
    try:
        text, enc = raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        text, enc = raw.decode("mbcs"), "mbcs"
    newline = "\r\n" if "\r\n" in text or "\n" not in text else "\n"
    return text.replace("\r\n", "\n"), enc, newline


def write_script(path, text, enc, newline, backup_root):
    content = text.replace("\n", newline).encode(enc)
    make_backup([path], backup_root, "script")
    atomic_write(path, content)
