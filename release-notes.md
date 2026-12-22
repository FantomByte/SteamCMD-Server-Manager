- **Cancel an update or a backup.** While one runs, there's a **Cancel** button at the bottom of the window, also for scheduled updates and other work in the background. It stops where that's safe: an unfinished backup is deleted, and the server is started again. Once a game's files are being replaced, the update is finished instead.
- **A check for room before each backup.** A backup that wouldn't fit isn't made, and an update that needs it doesn't start. If a backup would leave a drive low, **Back up now** asks first. Both send your drive alert. Drives that are low also show at the bottom of the window.
- **Services that run as a Windows account.** When you create a service, choose Local System or an account such as your own. **Change account…** does the same for a service you have. Windows needs the account's password, not a PIN. The app doesn't save it. Some games keep their worlds in the account's own folder, so after a change you have to copy them over. The app shows where.

Fixed:
- When a drive filled up during a backup, an incomplete backup could be kept. Now the backup fails and is removed.

Cancelling an update while SteamCMD works, and services with a Windows account, are new and only tested with stand-ins so far. Try them on a server that matters less first, and please report what doesn't work.
