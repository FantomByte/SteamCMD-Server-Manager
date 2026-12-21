- **Java.** **Settings → Java** installs the Java that Minecraft servers need and keeps it up to date. It uses Eclipse Temurin. An update stays in the same folder, so start scripts and services keep working. Servers running on it are stopped for the update, then started again.
- **NeoForge, Fabric and Forge.** Create a Minecraft server with one of these mod loaders, and update the loader on a server without a modpack. The world is backed up first, and you can go back to the previous version.
- **Messages and commands at set times.** On the **Automation** tab, have a message or a command sent to a server at the times you choose, or every so often. It works for games that take commands, such as Minecraft, Palworld and 7 Days to Die.
- **Who played.** The **History** tab can keep who played, when and for how long. It's off until you turn it on for a server, because it's about your friends: tell them.
- **Enough memory.** Before starting a server, the app checks that the PC has enough free memory for it, and asks you if it doesn't. Change or turn this off under **Settings → General**.
- **Moving to another PC.** Export the app's settings to a file and import them on another PC. Passwords, tokens and keys aren't in the file, and neither are the servers' own files.

Fixed:
- A Minecraft server that was just restarted could show as running before it was ready.
- When adding a Minecraft server, the version list could get stuck after changing the kind of server, or keep retrying without an internet connection.
- The **Add a server** page scrolls when the window is too small for it.
