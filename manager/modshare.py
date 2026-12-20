"""Helping players install the same mods as the server.

For Thunderstore games this makes an r2modman profile: a file players can import, or a code made by uploading that file to
Thunderstore, which r2modman and Thunderstore Mod Manager import with "Import profile, from code". Every game also gets a
plain list with links. Mods put there by hand can't be included, because it isn't known where they came from. The mods'
settings files are left out: on a server they can hold passwords."""
import base64
import io
import json
import re
import urllib.error
import urllib.request
import zipfile

from . import mods, modtools

UPLOAD = "https://thunderstore.io/api/experimental/legacyprofile/create/"


class ShareError(Exception):
    pass


def page(server, key):
    site = mods.source(server)
    if site == "thunderstore":
        owner, name = key.split("-", 1)
        community = server.d["mods"].get("site", "").rstrip("/").split("/")[-1]
        return f"https://thunderstore.io/c/{community}/p/{owner}/{name}/" if community else f"https://thunderstore.io/package/{owner}/{name}/"
    if site == "ficsit":
        return f"https://ficsit.app/mod/{key}"
    return ""


def split(found):
    """(mods players can be given, names of ones that can't)"""
    return [m for m in found if m.key], [m.name for m in found if not m.key]


def text_list(server, found=None):
    found = mods.installed(server) if found is None else found
    known, unknown = split(found)
    lines = [f"Mods on {server.name}:"]
    tool = modtools.tool(server)
    if tool:
        state = tool.state()
        lines.append(f"- {tool.name} {state['version'] or ''}".rstrip())
    lines += [f"- {m.name} {m.version}  {page(server, m.key)}".rstrip() for m in known]
    lines += [f"- {name} (installed by hand)" for name in unknown]
    return "\n".join(lines)


def _version(text):
    parts = [int(n) for n in re.findall(r"\d+", text or "")][:3]
    parts += [0] * (3 - len(parts))
    return {"major": parts[0], "minor": parts[1], "patch": parts[2]}


def _yaml(value):
    return json.dumps(value)  # a JSON string is a valid YAML string


def profile_text(server, found=None):
    """The export.r2x file of an r2modman profile."""
    found = mods.installed(server) if found is None else found
    known, _ = split(found)
    entries = []
    spec, tool = server.d["mods"], modtools.tool(server)
    if spec.get("source") == "thunderstore" and spec.get("package") and tool:
        entries.append((spec["package"].replace("/", "-"), tool.state()["version"]))
    entries += [(m.key, m.version) for m in known]
    lines = [f"profileName: {_yaml(server.name)}", "mods:"]
    for key, version in entries:
        v = _version(version)
        lines += [f"  - name: {_yaml(key)}", "    version:", f"      major: {v['major']}", f"      minor: {v['minor']}",
                  f"      patch: {v['patch']}", "    enabled: true"]
    return "\n".join(lines) + "\n"


def profile_file(server, found=None):
    """The bytes of an .r2z file."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("export.r2x", profile_text(server, found))
    return out.getvalue()


def profile_code(server, found=None):
    """Uploads the profile to Thunderstore and returns the code players enter. Call from a worker thread."""
    body = b"#r2modman\n" + base64.b64encode(profile_file(server, found))
    request = urllib.request.Request(UPLOAD, data=body, headers={
        "User-Agent": "SteamCMD-Server-Manager", "Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(request, timeout=30) as r:
            key = json.loads(r.read(65536)).get("key")
    except urllib.error.HTTPError as e:
        raise ShareError(f"Thunderstore didn't take the profile (error {e.code}). Save it as a file instead.")
    except (OSError, ValueError) as e:
        raise ShareError(f"Couldn't reach Thunderstore: {getattr(e, 'reason', e)}")
    if not key:
        raise ShareError("Thunderstore didn't send a code back. Save the profile as a file instead.")
    return key
