# SteamCMD-Server-Manager
companion tool for managing SteamCMD Dedicated Servers. Can be used to manage existing servers.

A Windows desktop app that starts, stops, configures and updates dedicated servers, and manages the services that run
them through [NSSM](https://nssm.cc). It supports Windrose, Satisfactory, Palworld, 7 Days to Die and Core Keeper so far.
Other games can be added with a definition file.

## Setup

1. Install Python 3.12, then run `py -3.12 -m pip install -r requirements.txt` in this folder.
2. Set the location of `steamcmd.exe` in `settings.json`.
3. In each file in `definitions`, set `install_dir` to where that server is installed. Delete the files for servers you
   don't have.
4. Double-click `Server Manager.bat`.

## Good to know

- Closing the app doesn't stop any server.
- Changing a service needs administrator rights. Windows asks each time, unless you choose
  **Run as administrator** in the app.
- Settings are only written while the server is stopped. If it's running, the button becomes
  **Stop, save and restart**.
- The previous version of every file the app changes is kept in `backups`. These copies include server passwords.
- Satisfactory's API token is stored in `secrets`, encrypted for your Windows account. On another PC or account, connect again.
- Palworld's player list needs its REST API, which you can turn on in the Settings tab.
- 7 Days to Die is saved and closed through its telnet console, so leave telnet on. Its settings file is
  `myserverconfig.xml`, and the start script has to use that one.
- Core Keeper's settings are the options in its start script, `LaunchActual.ps1`. That's a copy of the game's own
  `Launch.ps1`, which updates overwrite.
- If SteamCMD moves, change its location in `settings.json`.

## Adding another server

Each file in `definitions` describes one server; `windrose.json` is the example to copy. Restart the app to load a
new one. The main parts:

| Key | Meaning |
| --- | --- |
| `install_dir`, `executable`, `arguments` | What to run. `executable` is the game process itself, not a launcher or script. |
| `steam_app_id` | Used by the Update tab. Leave it out for servers that don't come from Steam. |
| `launcher` | Program that starts `executable`, if the game has a separate one. |
| `branches` | Steam versions to offer on the Update tab. |
| `start_script`, `needs_script` | The script that starts the server. Set `needs_script` to `true` if the server always has to be started through it. |
| `stop_method` | How to ask the server to close: `ctrl_c` (the default) or `window`, for servers without a console of their own. |
| `stop_timeout` | Seconds to wait for a clean shutdown. |
| `log` | Log file, plus the patterns for key events, "ready" and connected players. |
| `configs` | Config files and their fields. Settings not listed still appear, under "Other settings in the file". |

Field types: `text`, `secret`, `bool`, `int`, `float`, `choice`, `ip`, `readonly`, `file_choice`.

JSON and INI files are supported (`"format": "ini"`; `satisfactory.json` is the example). `"unreal_options"` is for INI
files that keep every setting on one `Name=(...)` line, as in `palworld.json`. `"xml_properties"` is for files made of
`<property name="..." value="..."/>` lines, as in `7_days_to_die.json`. `"script_options"` is for options in a
PowerShell start script, as in `core_keeper.json`. Other kinds, such as `.properties` files, need a new reader in
`manager/configs.py`.

A service belongs to a server when NSSM runs something from that server's `install_dir`.

## Tests

`py -3.12 -m unittest discover tests` uses temporary folders only.
