# SteamCMD-Server-Manager
companion tool for managing SteamCMD Dedicated Servers. Can be used to manage existing servers.

A Windows desktop app that starts, stops, configures and updates dedicated servers, and manages the services that run
them through [NSSM](https://nssm.cc). It supports Windrose, Satisfactory, Palworld, 7 Days to Die, Core Keeper,
Space Engineers, StarRupture, Valheim, V Rising, Terraria, Enshrouded, ARK: Survival Ascended, Sons of the Forest,
Project Zomboid, Conan Exiles, Abiotic Factor, Factorio and Minecraft (Java Edition) so far. Any other
dedicated server on Steam can be added by its App ID, with fewer features.

![A Valheim server's overview, with its players and buttons to start, stop and restart it](docs/overview.png)

Settings are edited as forms instead of in config files:

![The settings of a Valheim server](docs/settings.png)

## AI notice

This project was built with AI, which did most of the work.

I don't care if something is built by AI, as long as it works. I'm not a programmer and I don't enjoy coding, but I had a need, and I was able to get a working tool to fill it with minimal programming knowledge.

If you don't like that, don't use the tool. It's free, so why should I care? Go live your life how you see fit.

## Setup

Download `SteamCMD-Server-Manager.exe` from the
[latest release](https://github.com/FantomByte/SteamCMD-Server-Manager/releases/latest), put it anywhere and open it. The
first time, it opens the **Add a server** page. The app isn't code-signed, so Windows may warn about it: click
**More info**, then **Run anyway**.

The app checks GitHub for a new version when it opens and every few hours, and the button at the bottom left then offers
the update. Click that button any time to check, or to turn automatic checks off. Checking only works while this
repository is public. To update by hand, close the app and replace the `.exe`.

Your server list, backups and API tokens are kept separately, in
`%LOCALAPPDATA%\SteamCMD Server Manager`. To keep them next to the `.exe` instead, put a `settings.json` there, containing
just `{}` if you're starting fresh.

NSSM is only needed for running servers as services. Get it from [nssm.cc](https://nssm.cc); the app asks where it is
if it can't find it.

## Adding servers

![The page for adding a server you have, or installing a new one, here a new Paper Minecraft server](docs/add.png)

**A server you already have:** click **Find servers on this PC**, or choose its folder. The app looks in the first few
folder levels of each drive and in your Steam libraries. Then choose the script you start it with. Adding a server
doesn't change its files, unless you have the app create a start script for it.

**A new server:** choose the game, a name and where to install it. The page shows the exact folder and the free space
first. Servers are downloaded with SteamCMD, which **Settings → SteamCMD** can install for you (Terraria comes from
terraria.org). The app then creates a start script if the game needs one. If you stop a download, install to the same
folder again to carry on.

**Another Steam game:** choose **Another game (Steam App ID)…** and enter the App ID of its dedicated server, not of the game
itself. [SteamDB](https://steamdb.info) lists them. After the download, check which program is the server and enter its options,
which the game's own server guide lists. The app can then start, stop and update it and run it as a service, but has no settings
page or player list for it. It can't install servers that Steam only gives to accounts that own the game. Choosing the folder
of a server the app doesn't know adds it in the same way.

You can add several servers of the same game. Give each its own ports in its settings.

### Settings, start-up and the notification area

**Settings** holds what's set up once: **General**, **SteamCMD**, **Java**, **Alerts**, **Uptime Kuma**, **Web portal** and
**Discord**.

![Settings, General: starting with Windows, the notification area, the memory check and the CurseForge key](docs/app-settings.png)

Under **General**, choose whether the app starts when you sign in to Windows, normally or as administrator. As
administrator, Windows asks once to set it up, then never asks when you change a service. Either way it starts in the
notification area, without its window. Its icon there shows each server and how it is: click it to open the window,
or right-click and **Quit**. Closing the window keeps the app running there, unless you turn that off. Starting the app
again brings up the copy that's already running. **General** is also where the CurseForge API key is kept.

### Enough memory to start a server

Before a server starts, the app checks that the PC has enough free memory for it, because when memory runs out every server slows
down or crashes. It goes by the most the server used in the last 8 days, if its [history](#history) is recorded, or by the memory
limit in a Minecraft server's settings. If neither is known, it only looks for 2 GB. Servers that have just started are counted
with what they usually grow to. If it won't fit, you're asked whether to start it anyway, and friends can't start it. Under
**Settings → General**, choose how much to keep free for Windows, or turn the check off. Restarts, updates and services that
Windows starts itself aren't checked.

### Moving to another PC

**Export settings…** under **Settings → General** keeps the server list, sidebar, schedules, automation, alerts and other settings
in one file, for a new PC or after reinstalling Windows. Passwords, tokens and keys aren't in it. The servers' own files, worlds and
backups aren't either, so copy those yourself.

On the other PC, click **Import settings…** and choose the file. It lists the servers and whether their folders are there. If
they moved, **Find the missing ones in…** looks for them under another folder or drive. Importing replaces the app's settings on
that PC, keeps a copy of the ones it had, and sets up the scheduled tasks again. It then lists what's left to do, such as entering
passwords and creating the Windows services. Only import files you made yourself, because they say which programs to run.

### Arranging the sidebar

Drag servers in the sidebar to change their order, or onto a folder to put them in it. Right-click a server for **Move
to folder**, **New folder…**, **Move up** and **Move down**; right-click a folder to rename or remove it (its servers
stay); right-click empty space for a new folder. Drag the sidebar's edge to make it wider or narrower. The order, the
folders and the width are kept in `settings.json`.

### Copying a server

**Make a copy…** on a server's Overview tab copies it to a new folder, with its settings, mods and world, for example to try
a mod or a new setting without touching the real one. The copy's ports are moved, by 10 or more so they don't clash with
any server in the app, and it gets its own name. The first server isn't changed, and it can keep running: the app asks it
to save first.

Untick **Copy the world too** for a fresh server set up like the first one. It makes a new world when it first starts.

Worlds kept outside the server's folder come along into the copy's folder: Valheim's and Core Keeper's save folders, 7 Days
to Die's data folder, and V Rising's and Sons of the Forest's data. A Project Zomboid copy gets its own server name, so its
settings and world sit next to the first server's in your user profile. Satisfactory can't be copied, because every server
on a PC shares one saves folder. Neither can servers in a Steam library.

**App settings** on a server's Overview tab changes its name, folder or start script. **Remove from app** leaves the
server and its files alone. The list is kept in `settings.json`.

## Minecraft

The app manages Java Edition servers you already have: vanilla, Paper, Forge, NeoForge and Fabric. **Find servers on this PC**
lists folders with a `server.properties` and `eula.txt`, except ones with "backup" in their path. It can also create
all of these and CurseForge modpacks, and update them: see below.

### Creating a Minecraft server

Choose **Minecraft** under **Install a new server** on the **Add a server** page, then the kind:

- **Vanilla**: Minecraft's own server, from Mojang.
- **Paper**: the newest stable build of the version you choose, from PaperMC.
- **NeoForge**, **Fabric** or **Forge**: a server for your own choice of mods, with the newest version of the mod loader for the
  Minecraft version you choose (for Forge, the recommended one). Check first that the mods you want have a version for it. Then
  add them on the **Mods** tab.
- **CurseForge modpack**: enter the pack's CurseForge address (which needs a CurseForge API key), or download its server
  files in your browser and choose the zip. NeoForge packs get their mod loader installed; other packs' start scripts
  install theirs the first time they start.

Choose the memory, and agree to the Minecraft EULA. Downloads are checked against their makers' checksums. The app writes a
start script (except for modpacks), picks ports no other server uses, and turns on RCON with a new password so it can save
and stop the server properly. They need Java, which
[the app can install](#installing-and-updating-java). It checks that the version is new enough first.

Stop and restart servers from the app. It has the server save and close first, where NSSM on its own ends it after 1.5 seconds.
That works best with RCON on (Settings tab, with a password). Without it the app types into the server's window. Don't
forward the RCON port on your router.

### Installing and updating Java

![Settings, Java: the installed versions, one with an update](docs/java.png)

Minecraft servers run on Java, and new Minecraft versions sometimes need a newer one. **Settings → Java** shows which one your
servers run on and whether that's new enough. **Install Java** gets the version the newest Minecraft needs: Eclipse Temurin, from
Adoptium. Its checksum and signature are checked, and Windows asks for permission, because it's installed for the whole PC.

**Update…** puts the newest build of the same version in the same folder, so start scripts and services keep working, even if the
folder's name has the old version in it. The servers that run on it are stopped just for that, then started again. It isn't done
while another program is using that Java. If you have several versions, servers run on the one that's first on the PC's PATH.
Updating doesn't change which, and **Use for servers** does.

If that one is too old for a Minecraft server and a newer one is installed, the app uses the closest newer one, for that server
only. Updating a vanilla or Paper server puts it in the start script. When the app starts a server, the script finds a Java that
fits, without being changed. That doesn't work for a server that runs as a Windows service, or while the app runs as
administrator: there, the start script or the PATH has to name the right Java.

Services may only see a newly installed Java after Windows restarts. Java from other makers is shown, but not updated.
Servers for old Minecraft versions, with mods especially, may not work on a newer Java than they were made for.

### Updating vanilla Minecraft

A server whose start script runs Mojang's server jar has a **Minecraft** tab. Choose a newer release and click **Update…**.
The jar comes from Mojang and is checked against its checksum. The server stops, its world is backed up, the start script
is pointed at the new jar, and it starts again. The old jar stays, so **Go back to the previous jar** undoes it, though the
world also needs its backup restored, since it was opened in the newer version.

Ticked on **Game updates**, a vanilla server is updated to each new release on schedule. Players' Minecraft launchers move
to the newest release by themselves, so this keeps them able to join.

### Updating Paper

![The Paper tab of a Minecraft server, with a newer build and a newer Minecraft version](docs/paper.png)

Paper servers show PaperMC's logo. A server whose start script runs a Paper jar has a **Paper** tab. Builds come from PaperMC's download service and are checked
against its checksums. Updating stops the server, backs up its world, points the start script at the new jar and starts it
again. The old jar stays, so **Go back to the previous jar** undoes the last update. Only stable builds are offered.

Moving to a newer Minecraft version is a separate choice on the tab, because it upgrades the world and plugins may need new
versions too. The tab says when PaperMC has stopped supporting your version. If the start script's Java is
too old for it, the app has it run a newer one that's installed, and going back undoes that.

### Updating NeoForge, Fabric or Forge

![The NeoForge tab of a Minecraft server, with a newer version](docs/loader.png)

A server with one of these mod loaders and no modpack has a tab named after it. It offers newer versions of the loader for the same
Minecraft version, because mods are made for one. The loader's own installer is downloaded from its makers, checked against their
checksum, and run in a folder of its own while the server runs. Then the server stops, its world is backed up, the start script is
pointed at the new version, and it starts again. The old version stays, so **Go back to the previous version** undoes it. Loaders
aren't updated on the schedule. A modpack's loader is updated with the pack instead.

### Plugins and mods from Modrinth

![The Plugins tab of a Paper server, with updates for two plugins](docs/plugins.png)

Paper servers have a **Plugins** tab, and Fabric, NeoForge and Forge servers a **Mods** tab. **Add a plugin…** searches
[Modrinth](https://modrinth.com) for ones with a version for your server's Minecraft version and loader. What they need is added
too, and every download is checked against Modrinth's checksum. The server restarts if it's running.

What's already there is recognised by its checksum, also if you put it there by hand, so it can be updated from the same tab.
For that the app sends the files' checksums to Modrinth. Files that Modrinth doesn't know are listed, but can't be updated.
Before an update the worlds are backed up, and the old files are moved to the server's backups. Removed ones go there too. Tick
**Also update these on the schedule** to include them when the server is updated on its schedule.

On a server with a modpack only mods you added yourself are shown, because the pack's own are updated with the pack. Mods added
here are put back after a pack update, like the extra mods below. Players need most mods too: the search says which.

### Updating a modpack

A server with a `mods` folder has a **Modpack** tab. It updates NeoForge packs, such as All the Mods, from the server files
their makers publish:

1. The new version is unpacked into a folder of its own, your extra mods are added and NeoForge is installed. The server keeps
   running meanwhile.
2. The server stops and its world is backed up.
3. The pack's folders (`config`, `defaultconfigs`, `mods`, `kubejs`, `kubegroovy`, `libraries` and so on) are replaced. The
   world, `server.properties`, player lists, `user_jvm_args.txt` and `eula.txt` stay.
4. The server starts again, if it was running.

The last two old versions are kept in `Previous versions` in the server's folder, and **Go back to the previous version** puts the
newest one back. Changes you made to the pack's own settings are in there too. If a step fails, everything is put back.

**Extra mods** are ones you add to the pack yourself. An update leaves one out if the pack now has it, and stops before touching
the server if the pack lacks a mod it needs. The progress lists mods that the new version no longer has, because things from them
disappear from the world.

To check for and download new versions in the app, it needs a free API key from
[console.curseforge.com](https://console.curseforge.com/). Without one, download the server files from the pack's page and choose
**Update from a zip…**. The key is kept in `secrets` next to your server list and is only sent to CurseForge.

## Updating games

The **Game updates** page shows each server's installed and latest build. The app checks with Steam when it opens and every
6 hours, and asks once about each new build. Turn that off on the same page.

To update on a schedule, tick the servers, choose a day and time, and click **Save schedule**. This makes a Windows
scheduled task, so it works while the app is closed, but only while you're signed in to Windows. The task runs as
administrator, because services can't be stopped without that. Servers that were running are restarted. What happened is
listed under **History** and in `update-history.txt`, next to your server list. Worlds are backed up first (see below).

Modded Minecraft servers can be ticked too. On schedule they get their modpack's newest version from CurseForge, the same
way as **Download and update** on the Modpack tab, with your extra mods put back. That needs a CurseForge API key. Packs
whose makers only allow downloads in a browser are left for you to update on the Modpack tab. Paper servers get the newest
stable build of the Minecraft version they're on, never a newer Minecraft version. Vanilla Minecraft servers get Mojang's
newest release.

Java, NeoForge, Fabric and Forge aren't updated on schedule. The page lists the ones that have an update, and
[an alert](#alerts) can tell you.

If a server hasn't been updated for a long time, Steam may no longer have the details SteamCMD needs (`state is 0x6`). The
app then has it compare the files themselves instead. Don't delete a server's folder to get past this, as many games keep
their worlds in it.

### Cancelling

While an update, a backup or a download runs, there's a **Cancel** button for it at the bottom of the window. That includes
scheduled updates and other work in the background. It stops at the next point where that's safe:

- **During the backup or the download** nothing has changed yet. The server is started again if it was running, and an
  unfinished backup is deleted. SteamCMD keeps what it has downloaded for next time.
- **Once the server's files are being replaced** it's too late, and the update is finished. If SteamCMD was ended just as it
  began, the server is left stopped and the app says so. Update it again before starting it.
- Putting a version back after a failed update is always finished.

A cancelled scheduled update is tried again at its next time.

### Checking that a server works after its update

With **See whether each server works after its update** ticked, which it is unless you turn it off, a scheduled update is
followed by a test. The app waits up to 15 minutes for the server to answer the way it did before. If it doesn't, or it keeps
stopping, the old version and the backup from before the update are put back, the server is started again, and you get an
alert. The version that didn't work isn't tried again: a Steam game is held at its old build, and Minecraft waits for the next
version.

- A server that wasn't running isn't started for a test.
- For servers that can't be asked, the app goes by the log, or by whether the program is still running after 3 minutes.
  It never undoes an update only because it can't tell.
- If the old version can't be had any more, the server stays on the new one and the alert says so.
- Mods updated along with a Steam game aren't put back. The ones it had are in the server's `backups` folder.
- Updates you start yourself aren't tested.

### Staying on a build, and going back

Tick **Hold it at the installed build** on a server's Update tab to leave it out of the Game updates page and the schedule,
for example while mods catch up with a new version. Before each update the app notes the build and its Steam depot
manifests, so if an update breaks something, **Go back to the previous build** downloads exactly those files again with
SteamCMD, puts them over the server's, and holds it there. Worlds are backed up first. Steam keeps old builds, but only lets
accounts that may download the game have them; for most dedicated servers that includes the anonymous login the app uses.
Files that only the newer build had are left in place.

## Backups

Each server has a **Backups** tab. **Back up now** zips the server's worlds, and **Restore…** puts a backup back. What's there
before a restore is backed up first, so a restore can be undone. A running server is asked to save first if it can be
(Palworld through its REST API, 7 Days to Die through telnet, Terraria through its console,
Minecraft through RCON or its console), then copied while it runs. To
restore, the server is stopped and started again.

The app knows where each game keeps its worlds, including a save folder set in the start script or settings, such as
Valheim's `-savedir`. If a server keeps them somewhere else, for example because its service runs under another account,
choose the folder on the Backups tab. For a game added by its Steam App ID, choose it there too.

The **Backups and restarts** page sets:

- **Backups before updates** always happen, before updates of a game, its mods or its modpack, by hand or on a schedule.
  If the backup fails, the server isn't updated. A server that hasn't made a world yet has nothing to back up.
- **Where to keep backups.** Each server's backups go in a folder of their own in there. When you choose another folder,
  the app offers to move the backups you have to it, and says if there isn't enough room. Backups you leave behind stay
  where they are, but aren't listed any more.
- **How many to keep** of each server: the newest 10, the last one of each day for 7 days, and the last one of each week for
  4 weeks, unless you change it. Only days and weeks with a backup count. The rest are deleted when a new backup is made.
- **Every few hours** for running servers. This is done by the same background task as the Uptime Kuma page, so it also
  happens while the app is closed.
- **A second copy**, such as another drive or a network share.

Before a backup the app works out how much room it needs, on the drive it goes to and the one with the second copy:

- **If it wouldn't fit**, or would leave less than 0.5 GB, it isn't made, and an update that needed it doesn't start.
- **If it would leave the drive low**, below the limit on the Alerts page (20 GB unless you change it), **Back up now** asks
  first. Backups on a schedule are still made.

Both send [an alert](#alerts), once until the drive has room again. The bottom of the window also shows which drives are low.

Each new backup, and its second copy, is read back in full before older ones are deleted. One that's damaged is thrown away
and counts as failed, so the server isn't updated and an alert is sent if it was made on a schedule. **Check all** on the
Backups tab checks the ones you already have, and a backup is checked again before it's restored.

Unless you choose another folder, backups are in `world-backups` next to your server list, one zip per backup. Each zip has a `backup.json` that says where
its folders came from.

### Copies in the cloud

![Settings, Cloud backups: choosing the storage, and the recovery key](docs/cloud.png)

**Settings → Cloud backups** sends each server's newest backup to storage outside your home: Backblaze B2, anything that works
like Amazon S3, OneDrive or Dropbox. They're encrypted on this PC first, names included. The background task sends them, so it
works while the app is closed, at a speed you can limit. Older copies there are deleted by a rule of their own.

**Keep the recovery key somewhere other than this PC.** Without it nobody can open the backups. On a new PC, connect the same
storage with the same key, then use **From the cloud…** on a server's Backups tab. The app's settings are sent once a day too,
without passwords and keys, and **Get the app's settings back…** fetches them.

The app downloads [rclone](https://rclone.org) for this from its GitHub page when you connect, and checks it. The storage's keys
are in a file in the `secrets` folder next to your server list. You get an alert when sending fails three times in a row.

## Worlds

![The Worlds tab of a Minecraft server with three worlds](docs/worlds.png)

The **Worlds** tab lists a server's worlds, and can switch to another one, start a new one, or bring one in from a folder or zip,
such as a single player world or one from another host. The world it plays is backed up before each change and stays in the
list. A running server is stopped for it and started again.

It's there for Minecraft, Valheim, V Rising, Terraria, Palworld, ARK: Survival Ascended, Abiotic Factor and Enshrouded. In a
Palworld world from a co-op game, the player who hosted it has to start with a new character.

A Minecraft world that was played in a newer version than the server's is refused, because it would be damaged. One from an
older version works, but can't go back afterwards.

## Scheduled restarts

On the **Backups and restarts** page, tick the servers, choose the days and one or more times, such as `04:00, 16:00`, and
click **Save schedule**. Like scheduled updates, this makes a Windows scheduled task that runs as administrator while you're
signed in. Only servers that are running are restarted, and their worlds are backed up while they're stopped.

Players are warned beforehand, by default 15, 5 and 1 minutes before, where the game can be sent a message:

| Game | How | Needs |
| --- | --- | --- |
| Palworld | REST API announcement | The REST API and an admin password, on the Settings tab |
| 7 Days to Die | `say` through telnet | Telnet on, which the app needs anyway |
| V Rising | `announce` through RCON | RCON on, on the Server settings tab |
| Terraria | `say` in its console | Not running as a service |
| Minecraft | `say` through RCON, or in its console | RCON on if it runs as a service |

Valheim, Core Keeper, Satisfactory, Space Engineers, Windrose and StarRupture can't be sent messages from outside, so
they're restarted without a warning.

## History

![The History tab of a Valheim server: players, CPU and memory over the last day](docs/history.png)

A server's **History** tab shows its players, CPU and memory over the last day or week, and lists when it started, stopped, crashed
or was restarted. Red triangles mark crashes and automatic restarts. Point at the graphs to read out a moment.

It's recorded every minute by the background task that also runs the Uptime Kuma page, alerts and backups every few hours. If one
of those is on, it's recorded already. Otherwise click **Start recording** on the tab. Graphs go back 8 days. They're kept
in `history.db`, next to your server list.

### Who played

![The players of a Valheim server, when they were last seen and how long they played](docs/players.png)

Tick **Record who plays** to also keep who played on that server, when and for how long. It's off until you turn it on for a
server, because it's about your friends: tell them. Then choose **Players** or **Visits** next to it. It works for games that tell
the app names, and not just how many are playing. Names are kept on this PC for 90 days. When you turn it off, you're asked
whether to delete them.

## Automation

![The Automation tab of a Valheim server](docs/automation.png)

On a server's **Automation** tab, choose what the app does by itself:

- **Restart it when it uses more memory than** a limit for 3 minutes. Players are warned 5 minutes ahead in games that can show
  messages.
- **Restart it when it runs but stops answering** for 5 minutes. The app asks Minecraft, Palworld, Satisfactory and games with RCON
  directly, and others through Steam's server query. **Does it answer now?** shows whether that works for your server. A server that
  hangs often can't save. If it doesn't close when asked, it's ended by force, and goes back to its last autosave.
- **Stop it when nobody has played** for a while. Only for games that tell the app how many are playing, and only while that's
  certain. Uptime Kuma shows a stopped server as down.
- **Friends can start it**, from the web portal or Discord.

These need the server to run as a **Windows service**. It's done by a scheduled task of its own with administrator rights, so it works
while the app is closed and when nobody is signed in. A server is restarted this way at most once an hour. If it needs it again
sooner, it's left alone and you get an alert.

### Messages and commands at set times

![Messages and commands that a Minecraft server is sent at set times](docs/timed.png)

Under **Messages and commands** on the same tab, add a message to the players or a command, and choose the times and days, or have it
sent every so often. **Send it now** tries it. They're sent while the server runs, also while the app is closed, and the server
doesn't have to be a service. It works for games that take commands over RCON, telnet or their own API, such as Minecraft,
Palworld and 7 Days to Die, if that's on. If one doesn't get through, the history on **Game updates** says so.

### Letting friends start servers

**From the web portal:** on **Settings → Web portal**, tick **Friends can sign in** and choose a password for them. With it they
only see the servers you allow, whether those are up and how many are playing, and a **Start** button. It doesn't work while the PC
has [too little free memory](#enough-memory-to-start-a-server). The portal is only for your
own network or a VPN, so friends elsewhere need one of those, or a reverse proxy with HTTPS.

**From Discord:** **Settings → Discord** connects a bot that you make yourself, and explains how. Friends then write
`@Servers start Valheim` in the channel you choose, and the bot says when it's up. Everyone who can write there can start those
servers. The bot can't do anything else. Its token is kept in `secrets`, not encrypted, and is only sent to Discord.

## Alerts

**Settings → Alerts** sends a message to Discord, Gotify, ntfy or any address that takes JSON when:

- a server stops without being stopped from the app, which usually means it crashed,
- it keeps crashing (3 times in 15 minutes), and when it's running again,
- a scheduled update installs a new build,
- a scheduled update, restart or backup fails, or an update is undone,
- Java or a server's NeoForge, Fabric or Forge has a new version, once for each,
- a server is restarted automatically over memory or because it hangs, or that didn't help,
- a server is stopped because nobody plays, or a friend starts one, or
- a drive with servers or backups on it has less than 20 GB free, or has no room for a backup. You can change the limit. It's
  sent once, until the drive has room again.

Click **Send a test** to check the address. Crashes are noticed by the background task that also runs the Uptime Kuma page,
so this works while the app is closed and when nobody is signed in. A server stopped from the app, by its schedule, or by
stopping its service isn't taken for a crash. One whose window you close yourself is. The address is kept in
`settings.json`: treat it like a password.

## Windows services and their account

On a server's **Service** tab you can have it run as a Windows service through NSSM. Under **Runs as**, choose **Local System**
or **A Windows account**, such as your own. An account needs its password: the one for signing in to Windows, not a PIN. The app
checks it, allows the account to run services, and hands it to Windows, which keeps it. The app doesn't save it. When the
password changes, enter the new one with **Change account…**, or the service won't start.

**Change account…** also works for services you have already, once they're stopped. Some games, such as Valheim, keep their
worlds in the account's own folder unless told otherwise. After a change they start with none, so the app shows both folders for you to
copy the worlds over. Check the folder on the Backups tab as well.

## Console

Servers that can take commands get a command line under their log (or a **Console** tab):

| Game | How | Needs |
| --- | --- | --- |
| Palworld | RCON | RCON on and an admin password, on the Settings tab |
| V Rising | RCON | RCON on, on the Server settings tab |
| 7 Days to Die | Telnet | Telnet on |
| Satisfactory | Its API | The app connected on the In-game settings tab |
| Terraria | Typed into its console | Not running as a service. Answers appear in the log. |
| Minecraft | RCON, or typed into its console | RCON on if it runs as a service |

The app only ever connects to RCON and telnet on this PC, as neither is encrypted. Don't forward their ports.

## Players

The **Players** tab shows who's online, with **Kick** and **Ban** for Palworld (through its REST API), 7 Days to Die and
Terraria. It also edits the lists that games keep in files:

- Minecraft: who's allowed to join, admins and banned, by name. The app looks up the ID that belongs to each name. **Only let
  these players and the admins join** turns the allowlist on. A running server is told at once, through RCON or its console.
- Valheim: admins, banned, and who's allowed to join
- V Rising: admins and banned
- Palworld: banned
- Sons of the Forest: admins
- 7 Days to Die: admins and who's allowed to join. Once anyone is on the second list, only they and the admins can.
- Factorio: admins, by name
- ARK: Survival Ascended: admins, and who's allowed to join, which only counts with `-exclusivejoin`

Most games want one Steam ID per line. The help on the tab says which.

A copy of each list is kept with the settings backups before it's changed. Some games only read them when they start.

## Can players reach it?

The button on a server's Overview tab checks the most common reasons friends can't connect:

1. Is the server listening on its ports?
2. Does Windows Firewall let other computers in? **Allow in Windows Firewall** adds a rule for the server's program and
   removes any Block rules Windows made for it.
3. What's your public address? The app asks api.ipify.org.
4. For Valheim, 7 Days to Die, V Rising and Space Engineers, when they're listed publicly: does Steam's server list see the
   server at that address? If it does, the ports are open from the internet. For other games the app shows which ports to
   forward on your router.

## Mods

![The Mods tab of a Valheim server, with one mod update available](docs/mods.png)

The **Mods** tab lists a server's mods. It also installs, updates and turns off the tool that loads them:

| Game | Tool | Mods the app can add and update |
| --- | --- | --- |
| Palworld | [UE4SS, Palworld edition](https://github.com/Okaetsu/RE-UE4SS) | None |
| Windrose | [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS) | None |
| StarRupture | [StarRupture ModLoader](https://github.com/StarRupture-ModLoader/StarRupture-ModLoader) | None. Many update themselves |
| Valheim, V Rising | BepInEx | From Thunderstore |
| Satisfactory | Satisfactory Mod Loader | From ficsit.app |
| Terraria | [TShock](https://github.com/Pryaxis/TShock) | None |
| 7 Days to Die, Core Keeper | None needed | None |
| Minecraft | See [Updating a modpack](#updating-a-modpack) | Your extra mods are put back after each update |
| Space Engineers | None needed | None. The game updates its Workshop mods itself |

What was there is copied to the server's backups first, and your mods and settings are kept. If a mod stops the server from
starting, turn the tool off here. Tools and mods can also be updated along with the game.

To add a mod from Thunderstore or ficsit.app, paste the address of its page. Mods it needs come along. Mods you put there by hand
are listed but can't be matched to a page: add them by their address once, and the app replaces the loose file and keeps it
updated. Thunderstore doesn't publish checksums, so those downloads can't be checked any further. A new version of a game or tool can break
mods until their makers update them.

TShock needs the .NET Runtime it was made for, and the app says which one if it's missing.

### Sharing mods with players

**Share with players** on the Mods tab gives players the same mods as the server. For Valheim and V Rising it makes an
r2modman profile, as a code or a file, which r2modman and Thunderstore Mod Manager import with **Import profile**. Getting a
code uploads the list of mods to Thunderstore. Mods' settings aren't included, because on a server they can hold passwords,
and mods put there by hand can't be, because it isn't known where they came from. Every game also gets a list with links.

## Uptime Kuma

![The Uptime Kuma page, with an address to monitor for each server](docs/uptime-kuma.png)

**Settings → Uptime Kuma** turns on a small status page with an address for each server. Add one to Uptime Kuma as an **HTTP(s)**
monitor: it answers 200 while the server is running or starting, and 503 when it isn't, also if you stopped it yourself. Allow a
few retries so that updates and restarts don't set off an alert. `/status` lists all servers as JSON, and `/` shows them as a page.

It runs as a Windows scheduled task, so it works while the app is closed and when nobody is signed in. It can only be read from
this PC unless you choose **My network**, which opens its port in Windows Firewall for Uptime Kuma's address or your local
network. It shows server names, whether they're up and how many are playing, without a password, so don't forward its port on
your router. Up means that the server's program is running, not that players can connect.

## Web portal

**Settings → Web portal** turns on a web page for your servers, to use from a browser on another PC or your phone. Choose a
password of at least 10 characters, choose whether only this PC or your network may open it, and click **Save**. The page
shows the address to open, such as `http://192.168.1.10:8770/`. Like the Uptime Kuma page, it runs as a Windows scheduled
task, so it works while the app is closed and when nobody is signed in.

In the portal, every server shows its state, players, CPU and memory, build and log. You can back it up, check for updates,
and send it commands if it takes them through RCON, telnet or its API, and kick or ban players where the Players tab can.
Servers that run as a **Windows service** can also be started, stopped, restarted and updated. The others can't: the portal
runs in the background, where it can't reach their windows. Make them a service on their Service tab first. Friends can get a
password of their own that only starts servers: see [Letting friends start servers](#letting-friends-start-servers).

Keep it safe:

- It runs with administrator rights, because starting and stopping services needs them.
- It uses plain HTTP, so the password crosses the network unencrypted. Use it in your own network or over a VPN, or put a
  reverse proxy with HTTPS in front of it (it reads `X-Forwarded-Proto` and `X-Forwarded-Host`). Don't forward its port on
  your router.
- **Only from** limits Windows Firewall to some addresses, such as your VPN's subnet.
- After 5 wrong passwords an address waits 10 minutes, and after 30 from anywhere, everyone does. Sign-ins last until you
  sign out, 12 hours unused, or 7 days, and end when the portal restarts.


- Each game's picture and icon come from Steam and are kept in the `art` folder next to your server list.
- Closing the app doesn't stop any server.
- Changing a service needs administrator rights. Windows asks each time, unless you choose
  **Run as administrator** in the app.
- Settings are only written while the server is stopped. If it's running, the button becomes
  **Stop, save and restart**.
- The previous version of every file the app changes is kept in `backups`. These copies include server passwords.
- Satisfactory's API token is stored in `secrets`, encrypted for your Windows account. On another PC or account, connect again.
- Palworld's player list needs its REST API, which you can turn on in the Settings tab.
- 7 Days to Die is saved and closed through its telnet console, so leave telnet on. Its settings file is
  the one named in its start script. New servers get `myserverconfig.xml`, because updates overwrite `serverconfig.xml`.
- Core Keeper's settings are the options in the PowerShell script that its start script runs. Use a copy of the game's
  own `Launch.ps1`, because updates overwrite that one. If a clean install removed your script, click **App settings** to
  choose or create another one.
- Valheim's settings, StarRupture's name and ports, and V Rising's name and world are options in their start scripts.
  Choose the right script under **App settings**.
- StarRupture only loads its world by itself if `DSSettings.txt` exists. The World tab creates it.
- V Rising's other settings are saved in the `Settings` folder of its save folder, because updates overwrite the files in
  `VRisingServer_Data`.
- Space Engineers keeps its settings and worlds in an `Instance` folder in the server's own folder, unless you choose
  another one when you add it. Save the Server tab once before the first start. It can't run as an NSSM service, because NSSM couldn't ask it to save and close.
- Terraria only saves when told to in its console, so the app types `save` or `exit` there. Stopping its service any
  other way, including on the All services page or by shutting down Windows, loses progress since the last save. It
  doesn't come from SteamCMD, so there's no Update tab.
- The SteamCMD page installs and updates SteamCMD itself. The app downloads it from Valve and checks Valve's signature
  before running it. If SteamCMD moves, choose its new place there with **Use another copy…**. The location is kept in
  `settings.json`.

## Supporting another game

The `.exe` has its definitions inside, and also reads any in a `definitions` folder next to its `settings.json`.

Each file in `definitions` describes one game; `windrose.json` is the example to copy. Restart the app to load a
new one. The main parts:

| Key | Meaning |
| --- | --- |
| `executable`, `arguments` | What to run. `executable` is the game process itself, not a launcher or script. `{install_dir}` can be used in `arguments`. |
| `steam_app_id` | Used by the Update tab. Leave it out for servers that don't come from Steam. |
| `size_gb` | About how much space a new install needs. |
| `setup` | What to do after installing: `folders` and `files` to create, and `values` to fill in for each config. |
| `after_install` | What to tell the user once it's installed. |
| `brand` | The Steam App ID and icon of the game itself, for its pictures, and its colour. |
| `saves` | The folders that hold its worlds, for backups. Each has a `path`, and can take a `setting` (`config` and `field`) that overrides it, with `parent` to use the folder of a file. |
| `announce` | How to warn players before a scheduled restart: `via` `palworld_api` or `telnet`, or a `command` sent the same way as on the command line. `{message}` is replaced by the text. |
| `commands` | The command line: `via` is `rcon`, `telnet`, `console` or `satisfactory_api`, with some `examples`. |
| `rcon` | Where RCON's settings are: the `config`, and the fields that hold whether it's `enabled`, its `port` and `password`. |
| `player_actions` | Commands for Kick and Ban, with `{name}`. Not needed when the game has a player API. |
| `player_lists` | Lists of players kept in text files: `id`, `label`, `path` (`{saves}` is the usual save folder), `help`, and a `pattern` for each line. `format` is for files that aren't plain lines: `names`, `minecraft` or `7dtd`. `add` and `remove` are commands for a running server, and `switch` is the setting that turns the list on. |
| `worlds` | The Worlds tab: the folder worlds are `in`, the file each `has` or the `files` it's made of, and where the server's choice is kept (`setting` or `ini`). `swap` is for games that always play the same folder, so the others are kept beside it. `minecraft.json`, `valheim.json` and `enshrouded.json` show the three kinds. |
| `reach` | What "Can players reach it?" checks: `ports` (each with a `setting` or `default`, `count`, `protocol`, `offset`, and `when`), whether `steam` lists it (and `steam_when` a setting has one of some `values`), and a `note`. |
| `clone` | What changes in a copy of a server: its `ports` (moved), `name`, folders outside the server's folder that a setting can move (`data`), and what to `set` or `forget`. `project_zomboid.json` shows `rename`, for games that tell servers apart by a name. |
| `mods` | The Mods tab: the `tool` that loads mods and where it comes from, and the folder to `list`. `valheim.json` is the example for tools that are unpacked over the server. |
| `launcher` | Program that starts `executable`, if the game has a separate one. |
| `branches` | Steam versions to offer on the Update tab. |
| `start_script`, `needs_script` | The script that starts the server. Set `needs_script` to `true` if the server always has to be started through it. |
| `stock_scripts` | Scripts that come with the game, which updates overwrite. |
| `from_script` | Values read from an option in the start script, such as the name of a config file. `{$name}` uses one anywhere in the definition, and `{$start_script}` is the script itself. |
| `data_dir` | For games that can keep settings and worlds outside the server's folder. `{$data_dir}` is the chosen folder. |
| `stop_method` | How to ask the server to close: `ctrl_c` (the default) or `window`, for servers without a console of their own. |
| `console` | For servers that only save when told to in their console: the `save` and `stop` commands, and the setting that holds the world file. |
| `count_players` | The setting that holds the port, to count connections when the log can't show who is online. |
| `stop_timeout` | Seconds to wait for a clean shutdown. |
| `log` | Log file, plus the patterns for key events, "ready" and connected players. |
| `needs_config` | The `id` of a config file that has to exist before the server can start. |
| `service` | Suggested name and description for the service. Set `create` to `false` if the game can't run as one. |
| `configs` | Config files and their fields. Settings not listed still appear, under "Other settings in the file". |

Field types: `text`, `secret`, `bool`, `int`, `float`, `choice`, `ip`, `readonly`, `file_choice`, `hashed`.

JSON and INI files are supported (`"format": "ini"`; `satisfactory.json` is the example, and `terraria.json` for a file without sections). `"unreal_options"` is for INI
files that keep every setting on one `Name=(...)` line, as in `palworld.json`. `"xml_properties"` is for files made of
`<property name="..." value="..."/>` lines, as in `7_days_to_die.json`. `"script_options"` is for options in a
PowerShell start script, as in `core_keeper.json`, and `"batch_options"` for options in a `.bat` file, as in
`valheim.json`. `"xml_elements"` is for nested `<Name>value</Name>` files, as in `space_engineers.json`. Other kinds, such as `.properties` files, need a new reader in
`manager/configs.py`.

Give a config file `create` if the app may create it: its starting content, or `{}` to save only what differs from
`defaults_from`.

A service belongs to a server when NSSM runs something from that server's folder.

## Running from source

Install Python 3.12, run `py -3.12 -m pip install -r requirements.txt` in this folder, then double-click
`Server Manager.bat`. From source, the app keeps its data in this folder.

`py -3.12 -m unittest discover tests` runs the tests, which use temporary folders only.

To build the `.exe`, run `py -3.12 -m pip install -r requirements-build.txt`, then `py -3.12 -m PyInstaller build.spec`. It
ends up in `dist`.

To publish a release, set the version in `manager/__init__.py`, describe it in `release-notes.md`, commit, and push a tag
such as `v1.0.1`. GitHub then runs the tests, builds the `.exe` and publishes it. Everyone's app offers the
update after that. Keep the file name `SteamCMD-Server-Manager.exe`, because the updater looks for it.

## License

The code is under the [MIT License](LICENSE). The `.exe` also contains PyQt5, which is under the GNU GPL v3.
