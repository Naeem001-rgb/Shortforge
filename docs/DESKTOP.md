# ShortForge for Fedora

## Install and open your library

1. On Fedora 45 x86_64, open the ShortForge RPM in **Software** and select **Install**. Fedora may ask for your computer password to install the app.
2. Open **ShortForge** from Applications. It starts the local engine and opens your usual browser.
3. Sign in with Google or email. On a trusted laptop, select **Keep me signed in on this computer** before signing in. The operating system protects the saved login. Signing out forgets it.

After restarting your laptop, click **ShortForge** or **Library** in the installed Scout extension. Chrome may ask once whether it can open ShortForge. **Settings** in ShortForge includes optional startup at login. Your library works independently of the extension.

## Bring your existing work

ShortForge can copy a previous checkout’s library, account caches, footage and edits when you first open the installed app. It checks the copy before selecting it and keeps the original files. Existing cloud accounts continue to see their own catalogs.

For a previous installation in a different folder, right-click ShortForge in Applications and choose **Open a previous library…**. Select the previous project or its data folder. Each imported workspace is stored separately. **Open the default library** returns to the standard workspace. If ShortForge is already editing a different library, finish your edits and follow the switch notice.

The default installed workspace is `~/.local/share/ShortForge/workspace`. Additional imports live under `~/.local/share/ShortForge/imports/`. On desktops with a custom XDG data folder these locations use that folder. Back up your local footage and saved projects as well as your library database.

## Updates

Open the newer ShortForge RPM in **Software**. Updates replace application files and reuse your workspace. If an earlier version is still running, save any open work and follow the restart notice. [Build, sign and distribute a release](../packaging/fedora/README.md)

## For the publisher

The release carries the designated service’s public login configuration. Configure Google and an email sender in that project before onboarding customers. Submit the Scout ZIP to the Chrome Web Store, then use the assigned extension ID in the release build to enable the installation link. [Account service setup](ACCOUNTS.md)
