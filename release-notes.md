**Copy a server**

**Make a copy…** on a server's Overview tab makes a test copy of it in a new folder, with its settings, mods and world,
on ports that don't clash with your other servers. Untick **Copy the world too** to get a fresh server set up the same way.
The first server isn't changed, and can keep running while it's copied.

**Seven more games**

Enshrouded, ARK: Survival Ascended, Sons of the Forest, Project Zomboid, Conan Exiles and Abiotic Factor can be installed
and set up from the app, with their settings as forms, their players, logs, backups and port checks. ARK and Conan Exiles
take commands through RCON, and the app saves the world through it before it stops them. Project Zomboid is sent `save`
and `quit` in its window.

Factorio's dedicated server only comes with the game, so add a Factorio install you already have with **Choose its
folder…** under **A server you already have**. The app writes a start script that makes a world on the first start.

These were written from the games' documentation and haven't been tried on real servers yet. If something doesn't work,
please open an issue.

**Web portal**

See and control your servers from a browser on another PC or your phone. Turn it on, and choose a password, on the new
**Web portal** page. It keeps running while the app is closed.

Every server shows its state, players, CPU and memory, build and log, can be backed up and checked for updates, and can be
sent commands if it takes them through RCON, telnet or its API. Servers that run as a Windows service can also be started,
stopped, restarted and updated from the portal.

It uses plain HTTP: use it in your own network or over a VPN, or behind a reverse proxy with HTTPS. Don't forward its port
on your router.

**To update from 1.6.0,** click the button at the bottom left of the app. If it doesn't find this version, download
`SteamCMD-Server-Manager.exe` below and replace your copy. Your servers and settings are kept.

The app isn't code-signed, so Windows may warn about it the first time. To open it anyway, click **More info**, then
**Run anyway**. Needs 64-bit Windows 10 or 11.
