**Game updates that failed with `state is 0x6` now work.** This could happen to a server that hadn't been updated for a long
time. The app now has SteamCMD compare the server's files instead, so you don't have to delete anything.

**UE4SS for Palworld**

Palworld has a new **UE4SS** tab for the [mod loader](https://github.com/Okaetsu/RE-UE4SS):

- Install or update it with one click. The download is checked before it's used
- Your mods, which ones are on, and your settings are kept, and what was there is backed up first
- Turn it off if a mod stops the server from starting
- It can be updated along with the game, also on the schedule. This is off until you tick it

A new version of UE4SS or Palworld can break mods until their makers update them. The app names the mods most likely to be
affected before you update.

**To update from 1.2.0,** click the button at the bottom left of the app. If it doesn't find this version, download
`SteamCMD-Server-Manager.exe` below and replace your copy. Your servers and settings are kept.

The app isn't code-signed, so Windows may warn about it the first time. To open it anyway, click **More info**, then
**Run anyway**. Needs 64-bit Windows 10 or 11.
