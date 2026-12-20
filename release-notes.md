Fixes for problems found while testing 1.7.1 with real servers.

- **Backups:** a file the game had partly locked could be saved cut off, and a restore would put that damaged file back.
  Such a file is now left out, and the backup says so. Restoring an incomplete backup warns you first and keeps your current
  version of the files it lacks, also for backups made by 1.5.0 to 1.7.1. For a backup you can rely on, stop the server first
- **Alerts:** a crash within 15 minutes of stopping or restarting a server from the app is now reported too
- **Copy a server:** a copy of a Palworld server with its own start script now gets its own port. **If you made one with
  1.7.1,** add `-port=` and another port to the copy's start script, because it uses the same port as the first server
- **Web portal:** many passwords tried at the same moment no longer get past the limit of 5. It also shows each server's game
- **Window:** the buttons on the Overview tab are no longer cut off, and the Players tab scrolls instead of overlapping

The seven games added in 1.7.1 still haven't been tried on real servers. If something doesn't work, please open an issue.

**To update from 1.7.1,** click the button at the bottom left of the app. If it doesn't find this version, download
`SteamCMD-Server-Manager.exe` below and replace your copy. Your servers and settings are kept.

The app isn't code-signed, so Windows may warn about it the first time. To open it anyway, click **More info**, then
**Run anyway**. Needs 64-bit Windows 10 or 11.
