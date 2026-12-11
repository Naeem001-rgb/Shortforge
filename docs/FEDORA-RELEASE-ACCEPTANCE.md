# ShortForge Fedora release acceptance

**Decision — approved for a private Fedora 45 x86_64 pilot.** The reviewed installer is `shortforge-0.2.0-2.fc45.x86_64.rpm` with the optional Scout 0.6.0 extension. Its SHA-256 is `4462a4c18d908c5a5203490e6959c169051c1ba53471e22b3ca3784de5d47486`.

## What was verified

| Buyer workflow | Observed result |
| --- | --- |
| Install on a clean computer | Fedora installed the RPM and its declared desktop dependencies. An ordinary user opened the installed app. Node, npm, pip and development tools were unnecessary. |
| Open the app or use Scout | The app menu started the engine and handed the Library URL to the default browser. Scout uses a fixed OS application link on an intentional click. Native activation checks the listener, OS user, release and selected workspace. Concurrent clicks started one engine. |
| Save and reopen a real edit | A clean Fedora VM saved generated footage, opened it with the bundled Concat editor and saved an edit. A real guest reboot preserved the media checksum and edited timeline. Opening the Scout URI started the engine again. |
| Upgrade | Fedora upgraded release 1 to the exact release 2 RPM above. After another guest reboot, the original clip and edit reopened in Concat. Package verification passed and the OS still recognized the application link. |
| Stay signed in | A synthetic rotating identity provider exercised the packaged account endpoints with Fedora's real Secret Service. The selected browser's saved login survived an OS reboot and package upgrade. Signing out revoked it. Cancelling a Google attempt or signing out a temporary account in another tab preserved the previously trusted browser. |
| Preserve existing libraries | A source-checkout migration and the local installation were compared with the original databases. Clip records, media hashes and saved edits matched. Project paths were translated in the copies. Originals and inactive workspaces remained isolated from the editor. |
| Start at login | Startup was off by default. Enabling it through the installed app created a valid desktop startup entry. Turning it off removed the entry. |
| Release integrity | Independent reviewers checked the RPM contents, desktop metadata, extension permissions, source archive headers and checksums. Two builds from identical frozen inputs produced byte-identical unsigned artifacts. |

The clean VM used a URL recorder as its default browser and a virtual display for the real native editor. The local installation opened the owner's existing browser and reached the live Google authorization service. The automated credential test used a simulated identity provider. A first-time external buyer's live registration and email delivery remain to be verified.

The final backend run passed 499 tests with 13 conditional skips. All 98 extension and shared-client tests passed. TypeScript checks, dashboard and extension builds, Ruff, Prettier and whitespace checks passed.

## Public distribution

The private pilot is unsigned. Public distribution requires a publisher signing identity and trusted download channel. Publish Scout with its Chrome Web Store listing if the extension is offered to buyers. Complete the matching native dependency source distribution, verify a fresh external email and Google signup, and confirm the sender delivers confirmation and recovery emails. [Publisher build and distribution guide](../packaging/fedora/README.md)

[Customer installation and upgrades](DESKTOP.md)
