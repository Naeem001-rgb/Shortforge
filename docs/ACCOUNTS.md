# Accounts and synced libraries

ShortForge uses Supabase Auth for email/password and Google sign-in. Each account has its own library. ShortForge syncs saved links, titles, permission notes, workflow status, deletions, and uploaded source footage. Concat timelines, exports, publishing credentials, and speech jobs live on the editing computer.

## Connect a free project

1. Create a **Free** project at [supabase.com](https://supabase.com/dashboard). Open its SQL Editor and run the [ShortForge library migration](../supabase/migrations/202612090001_shortforge_library.sql) once. It creates the catalog, row-level access policies, and a private footage bucket.
2. In **Project Settings → API Keys**, copy the publishable key. Get the project URL from **Connect**. On each device, put the same two values in the repository’s root `.env`. Use the client publishable key (`sb_publishable_…`) or legacy public anon key. Administrative and service-role keys bypass access policies and do not belong in these settings.

   ```dotenv
   SUPABASE_URL=https://YOUR_PROJECT_REF.supabase.co
   SUPABASE_PUBLISHABLE_KEY=sb_publishable_YOUR_KEY
   ```

3. In **Authentication → URL Configuration**, set the Site URL to `http://127.0.0.1:8787` and add these redirect URLs. The wildcard on the callback allows the one-use flow identifier and email confirmation return. The second address supports links from older installations.

   ```text
   http://127.0.0.1:8787/api/security/account/callback**
   http://127.0.0.1:8787/api/security/account/confirmed
   ```

4. In **Authentication → Sign In / Providers**, enable **Email** with password sign-in and email confirmation. For public signups and password resets, configure a sender in **Authentication → SMTP Settings**. Supabase’s built-in sender delivers only to addresses on the project team. For a small private project, a Gmail account with two-step verification and an eligible app password can send through `smtp.gmail.com` on port 587 with STARTTLS. Put SMTP credentials in Supabase. [Supabase email delivery](https://supabase.com/docs/guides/auth/auth-smtp) · [Google app passwords](https://support.google.com/accounts/answer/185833)
5. Enable **Google** in the same provider settings. Create a **Web application** OAuth client in Google Auth Platform. Register the callback URL displayed by Supabase, usually `https://YOUR_PROJECT_REF.supabase.co/auth/v1/callback`. Enter its client ID first in **Client IDs** and its matching secret in **Client Secret (for OAuth)** in the Supabase Google provider. A Chrome extension client does not issue the secret required for web sign-in. For an OAuth app in testing, add the intended Google accounts as test users. This client is separate from ShortForge’s optional YouTube publishing client. [Google provider setup](https://supabase.com/docs/guides/auth/social-login/auth-google)
6. Open **ShortForge** from Start on Windows or Applications on Mac and Fedora. For a source checkout, run `npm start` on the editing computer and open **http://127.0.0.1:8787**. Sign in to use Library, Studio and Settings. Each computer runs its own engine and connects to the shared Supabase project over HTTPS.

## Sign in and sync

Choose **Create an account** for email signup. After confirmation, sign in with the same email and password. **Continue with Google** handles both new and returning Google accounts. For password recovery, open the emailed link on the device where you requested it, then return to the original ShortForge tab.

Open ShortForge on a second device and sign in to the same account to see its library. Uploaded footage is restored on demand when you download it or open it in Studio. The per-file limit for synced uploads is 50 MiB. The Library refreshes while visible. If a network request is interrupted, pending catalog changes retry on the next sync. **Sign out** is in the sidebar.

Choose **Keep me signed in on this computer** with email or Google to reopen your library after a restart. The browser keeps its own random handle and the computer protects the renewable login with its operating-system keyring. ShortForge checks the login with Supabase when you return. **Sign out** forgets that browser and disconnects its linked Scout session. If a locked keyring prevents restoration, unlock it and retry, or select **Forget saved sign-in** to start again. Trusted sign-ins expire after 30 days without a successful renewal. Device-only passwords and password recovery use temporary sessions. People with access to your operating-system account can access your local video files.

## Existing device-only libraries

Existing clips stay in their original SQLite database. They are never assigned to the first person who signs up. To reopen the original workspace, remove the two Supabase values, set `SHORTFORGE_LOCAL_ONLY=1` and choose a `SHORTFORGE_LOCAL_PASSWORD` in the local `.env`, and restart the engine. To return to accounts, restore the project settings. A cloud account starts with an empty library and syncs only the videos added to it.

## Free plan

Supabase Free includes 500 MB of Postgres storage, 1 GB of file storage, and 50,000 monthly active users. The allowance is shared across accounts in the project. Saving source links uses much less storage than uploading footage. Free projects may pause after a week of inactivity and can be resumed from the dashboard. [Supabase pricing](https://supabase.com/pricing)
