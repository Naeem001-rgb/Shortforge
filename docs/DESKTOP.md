# Install and update ShortForge

## Choose your installer

| Your computer | What to open | Where to find the installed app |
| --- | --- | --- |
| Windows 10 or 11 with an Intel or AMD 64-bit processor | The Windows x64 **.msi** | **Start → ShortForge** |
| Apple silicon Mac with macOS 15 or newer | The **macOS-arm64.pkg** | **Applications → ShortForge** |
| Intel Mac with macOS 15 or newer | The **macOS-x86_64.pkg** | **Applications → ShortForge** |
| Fedora 45 x86_64 | Open the **.rpm** in Software and choose **Install** | **Applications → ShortForge** |

On a Mac, **Apple menu → About This Mac** shows your chip. Choose the Apple silicon package if it says **Apple M** followed by a number. Choose the Intel package if it says **Intel**.

The installers place ShortForge on the computer for all its users. Your operating system may ask an administrator to approve installation. Each user keeps their own settings, sign-in, and local files.

## Open your library

Click **ShortForge**, then sign in with Google or email in your usual browser. On a trusted computer, choose **Keep me signed in on this computer**. ShortForge uses Windows account protection, the macOS login Keychain, or the Linux system keyring. Signing out removes that browser’s saved sign-in.

After restarting, click the app icon or choose **Library** in the installed Scout extension. Your browser may ask for permission to open ShortForge the first time. **Settings** includes optional startup at login.

## Keep existing work

Install the newer package over the existing version. Program files are replaced and your personal library is kept. Finish a current edit before restarting the app to use an update.

ShortForge can copy an existing checkout’s library, account caches, footage and edits. It verifies the migrated copy and preserves the originals. For another folder, choose **Open a previous library** from the ShortForge Start menu folder on Windows, the app or Dock menu on macOS, or the application menu actions on Fedora. **Open the default library** returns to the regular workspace.

| System | Default private workspace |
| --- | --- |
| Windows | `%LOCALAPPDATA%\ShortForge\workspace` |
| macOS | `~/Library/Application Support/ShortForge/workspace` |
| Linux | `~/.local/share/ShortForge/workspace` or the configured XDG data folder |

The account catalog syncs online. Back up local footage and saved Studio projects as well as the library database.

## Release builds

Windows consumer distribution supports Authenticode signing. Mac consumer distribution supports Developer ID signing and Apple notarization. The release guides describe the identities, verification and native test steps. [Windows](../packaging/windows/README.md) · [macOS](../packaging/macos/README.md) · [Fedora](../packaging/fedora/README.md)
