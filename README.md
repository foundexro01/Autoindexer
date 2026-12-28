# AutoIndexer (Windows EXE)

A simple Windows desktop app that checks which of your pages are **not indexed in Google** and submits / requests indexing automatically. Google first, with plug-in support for **IndexNow (Bing, Yandex, Seznam, Yep, Brave, DuckDuckGo)** and **Bing Webmaster API** already wired.

## For end users: 3 steps on the Home tab

1. **Connect Google** — one click, then sign in with the Google account that owns your website. Your Search Console sites are loaded automatically; pick yours from the list. No Google Cloud setup needed.
2. **Add your pages** — paste your `sitemap.xml` URL (all URLs are loaded automatically), or choose a `.txt`/`.csv` list, or add single URLs.
3. **Check & Submit Now** — Google's official API checks each page and submits missing ones. Use **Results** to filter statuses, export a CSV, or click **Request Indexing in Google Search Console** (copies your unindexed URLs and opens URL Inspection).

Optionally tick **Repeat automatically** to run checks in the background. Advanced settings (other engines, quota, cache, custom credentials) are on the **Advanced** tab.

## Important: what Google allows

| Capability | Status |
| --- | --- |
| Check if a URL is indexed | **Official API** (Search Console URL Inspection API, 2,000 calls/day/property) |
| Auto-submit JobPosting / BroadcastEvent | **Official API** (Google Indexing API) |
| Auto-submit ordinary web pages | **Restricted since 2023** — Google returns 403 for most sites; "Request Indexing" is only offered in Search Console |

The app uses official APIs only — no scraping or browser automation of Google. When Google rejects a normal page, the app says so plainly and gives a one-click **Request Indexing in Google Search Console** button. For fully automatic submission of regular pages to other engines, enable **IndexNow** (host `<key>.txt` at your site root) or the **Bing Webmaster API** in **Advanced**.

## Publish your own EXE (one-time Google setup)

To give users one-click sign-in with **zero Cloud setup**, create **one** Google Cloud OAuth Desktop client and bundle it in the EXE:

1. [Google Cloud Console](https://console.cloud.google.com/) → create/select a project → **APIs & Services → Library** → enable **Google Search Console API** and **Indexing API**.
2. **OAuth consent screen** → User Type **External** → Create → fill in app name, user support email, developer contact, **Application home page** and **Privacy policy** link → add scopes `webmasters.readonly`, `indexing`, `userinfo.email`, `openid`.
3. **Credentials → Create Credentials → OAuth client ID → Desktop app** → Download JSON.
4. Save it as **`assets/oauth_client.json`** in this project folder (it is bundled into the EXE by `build.bat` and is not shown to end users). **This file contains your `client_secret` and is gitignored — never commit it to a public repository.** Copy `assets/oauth_client.example.json` as a template for other contributors.
5. **Publish for real public users (no Test users list):**
   - **OAuth consent screen → Publishing status → Publish App** (removes the 7-day token expiry and the test-user restriction).
   - Because `webmasters.readonly` / `indexing` are sensitive scopes, Google requires **OAuth verification** before arbitrary Google accounts can sign in without an "unverified app" warning or a user cap. In **OAuth Branding → Verify Branding**, then **Verification Center → Data access**, submit the scope justification plus an unlisted YouTube demo video showing the consent screen (with app name and client ID in the address bar) and the app using each requested scope. Google's review can take up to ~10 days. Requirements: a public home page describing the app, a privacy policy on the same domain disclosing how Google data is used, and a domain verified in Search Console.
6. Run `build.bat` → `dist\AutoIndexer.exe` and `dist\AutoIndexer_Setup.exe`.

End users now only click **Connect Google**, sign in with the Google account owning their site, and pick their property. Advanced users can still supply their own OAuth Desktop client JSON or a service-account JSON in **Advanced**.

### Build and installer

Double-click `build.bat` (Python 3.10+ on PATH; dependencies install automatically). It produces:

- `dist\AutoIndexer.exe` — standalone portable EXE (copy anywhere and run).
- `dist\AutoIndexer_Setup.exe` — proper Windows installer (built with Inno Setup if installed; install with `winget install JRSoftware.InnoSetup`).

The installer installs per-user to `%LOCALAPPDATA%\Programs\AutoIndexer` (no admin rights needed), adds a Start Menu entry and an optional desktop shortcut, and creates an Uninstall entry in Windows Settings. Settings, cached results, and logs are stored per user in `%APPDATA%\AutoIndexer` and are preserved on uninstall.

### Run from source

```bat
python -m pip install requests google-auth google-auth-oauthlib pillow
python main.py
```

### Website & Vercel deploy

The `site/` folder is a complete static website for `https://autoindexer.foundexro.in/` (landing page, download page, privacy policy, terms, SEO structured data, sitemap, `llms.txt`, OG image). Deploy it to Vercel as-is; see `site/UPLOAD.txt` for the exact Vercel + Google Search Console + Google OAuth Branding steps. Rebuild the EXEs with `build.bat`, copy them into `site/downloads/`, and update the SHA-256 hashes in `site/download.html` before redeploying.

### Project layout

```
main.py                 Entry point
app/config.py           Config / state / log storage
app/sitemaps.py         Sitemap + URL file readers
app/google_client.py    Google OAuth, site discovery, URL Inspection & Indexing API
app/engines.py          IndexNow & Bing adapters + engine registry
app/engine.py           Scan / check / submit orchestrator
app/ui.py               Simple 3-step Tkinter desktop GUI
assets/oauth_client.json       (secret, gitignored) Bundled Google OAuth Desktop client
assets/oauth_client.example.json Template for the OAuth Desktop client
site/                   Vercel-ready marketing + legal website (SEO + GEO)
build.bat               PyInstaller EXE + Inno Setup installer build
installer.iss           Inno Setup installer script
make_icon.py            Regenerates assets/app.ico
tests/smoke.py          Offline regression tests
```
