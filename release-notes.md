Fixed:
- **"Needs Java 25 or newer, but the start script runs Java 8", with Java 25 installed.** When the first Java on the PC's PATH is too old for a Minecraft server, the app now finds a newer one that's installed. Updating a vanilla or Paper server puts it in that server's start script, and going back undoes that. Other servers aren't affected.
- Starting a server from the app gives its start script a Java that fits its Minecraft version, modpacks included. This doesn't cover servers that run as a Windows service, or the app running as administrator.
- New servers, and the installers of NeoForge, Fabric and Forge, get a Java that's new enough too.
