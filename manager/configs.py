"""Reading, checking and safely writing the JSON and INI files a definition describes."""
import datetime
import glob
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess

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


def get_path(data, path):
    for key in path:
        if not isinstance(data, dict):
            return None
        key = _find_key(data, key)
        if key is None:
            return None
        data = data[key]
    return data


def set_path(data, path, value):
    for key in path[:-1]:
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


def read_ini(path):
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
            values[key] = _ini_typed(value)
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
        heads = [i for i, line in enumerate(lines) if line.strip().lower() == f"[{section}]".lower()]
        if heads:
            lines.insert(heads[0] + 1, new)
        else:
            while lines and not lines[-1].strip():
                lines.pop()
            lines += ([""] if lines else []) + [f"[{section}]", new]
    return bom + (newline.join(lines) + newline).encode(enc)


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
        self.read = {"ini": read_ini, "unreal_options": read_options}.get(spec.get("format"), read_json)
        self.fields = []
        for section in spec["sections"]:
            for f in section["fields"]:
                if "path" not in f:
                    f["path"] = self.root + [f["key"]]
                f.setdefault("id", f["path"][-1])
                self.fields.append(f)

    def files(self):
        """Matching files. If a save exists under several game versions, only the newest counts."""
        if "path" in self.spec:
            p = os.path.join(self.install_dir, self.spec["path"])
            return [p] if os.path.isfile(p) else []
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
            out.append((value, f"{name or 'Unnamed world'} ({str(value)[:8]})", p))
        return out

    def load(self, path):
        """Returns ({field id: value}, [extra fields found in the file])."""
        data, _ = self.read(path)
        defaults = self._defaults()[0]
        for p, value in leaves(defaults):
            if get_path(data, p) is None:
                set_path(data, p, value)
        return {f["id"]: get_path(data, f["path"]) for f in self.fields}, self._extra_fields(data)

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
            if tuple(k.lower() for k in path) in known:
                continue
            kind = ("bool" if isinstance(value, bool) else "int" if isinstance(value, int)
                    else "float" if isinstance(value, float) else "text")
            tag = re.search(r'"TagName":\s*"(?:WDS\.Parameter\.)?([^"]+)"', " ".join(path))
            extra.append({"id": "extra:" + "/".join(path), "path": list(path), "type": kind,
                          "label": tag.group(1) if tag else path[-1], "value": value})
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
            if f["type"] == "ip" and v:
                try:
                    ipaddress.ip_address(v)
                except ValueError:
                    out.append(f"{f['label']} isn't a valid IP address.")
        for rule in self.spec.get("rules", []):
            if rule["type"] == "flag_matches_text":
                flag, text = bool(values.get(rule["flag"])), bool(values.get(rule["text"]))
                if text and not flag:
                    out.append(rule["text_only"])
                if flag and not text:
                    out.append(rule["flag_only"])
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
        data, raw = self.read(path)
        if self.read is read_ini:
            content = edit_ini(raw, changes)
        elif self.read is read_options:
            content = edit_options(raw, changes, self._defaults()[1])
        else:
            for json_path, value in changes:
                set_path(data, json_path, value)
            content = encode_json(data, raw)
        folder = os.path.basename(os.path.dirname(path))
        related = []
        for pattern in self.spec.get("also_backup", []):
            related += glob.glob(os.path.join(glob.escape(self.install_dir),
                                              pattern.replace("{folder}", glob.escape(folder))))
        pairs = make_backup([path] + related, self.backup_root, self.id)
        try:
            atomic_write(path, content)
            self._after_save(path)
        except Exception:
            for original, copy in pairs:
                with open(copy, "rb") as f:
                    atomic_write(original, f.read())
            raise
        return os.path.dirname(pairs[0][1])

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
