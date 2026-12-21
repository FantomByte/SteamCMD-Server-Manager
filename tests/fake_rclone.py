"""Stands in for rclone in the tests: a folder is the storage. It keeps crypt's promise that names made with another key aren't
listed, by putting the key in the folder's name. Usage: fake_rclone.py STORAGE command..."""
import configparser
import json
import os
import shutil
import sys

store, args = sys.argv[1], sys.argv[2:]
config = args[args.index("--config") + 1]
with open(os.path.join(store, "calls.txt"), "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
known = configparser.ConfigParser(interpolation=None)
known.read(config, encoding="utf-8")


def end(code, text):
    print("2026/12/21 10:00:00 ERROR : " + text, file=sys.stderr)
    sys.exit(code)


def place(where):
    name, _, path = where.partition(":")
    if len(name) == 1:
        return where  # a drive letter
    if name == "backups":
        inside = known["backups"]["remote"].partition(":")[2]
        return os.path.join(store, inside, "key-" + known["backups"]["password"][:8], path)
    return os.path.join(store, path)


if os.path.exists(os.path.join(store, "offline")) and args[0] != "obscure":
    end(1, "Failed: no such host")
if args[0] == "obscure":
    print(sys.stdin.readline().strip()[::-1])
elif args[:2] == ["config", "create"]:
    with open(config, "a", encoding="utf-8") as f:
        f.write(f"[{args[2]}]\ntype = {args[3]}\ntoken = made-up\n\n")
elif args[0] == "lsjson":
    if not os.path.isdir(place(args[1])):
        end(3, "error listing: directory not found")
    print(json.dumps([{"Name": e.name, "Size": e.stat().st_size, "IsDir": e.is_dir()} for e in os.scandir(place(args[1]))]))
elif args[0] == "copyto":
    os.makedirs(os.path.dirname(place(args[2])), exist_ok=True)
    print("2026/12/21 10:00:00 NOTICE: 1 MiB / 2 MiB, 50%, 1 MiB/s, ETA 1s", file=sys.stderr)
    shutil.copyfile(place(args[1]), place(args[2]))
elif args[0] == "cat":
    print(open(place(args[1])).read(), end="")
elif args[0] == "deletefile":
    if os.path.exists(os.path.join(store, "keep")):
        end(1, "not allowed")
    os.remove(place(args[1]))
else:
    end(2, "unknown command")
