"""Reading, checking and safely writing the JSON and INI files a definition describes."""
import datetime
import glob
import ipaddress
import json
import os
import re
import shutil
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


def atomic_write(path, content):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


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
        self.read = read_ini if spec.get("format") == "ini" else read_json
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
        return {f["id"]: get_path(data, f["path"]) for f in self.fields}, self._extra_fields(data)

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
                shutil.copy2(copy, original)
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
