# Hunter

Download a whole video, or just the parts you need, from YouTube, Instagram, X, Facebook, TikTok, Vimeo, Reddit, Twitch, news sites and the roughly 1,800 other sites yt-dlp supports. Then drop the result straight into your Premiere Pro project. Works on Windows and Mac.

## Install (once)

The Windows and Mac versions are separate downloads (**Hunter-Windows.zip** and **Hunter-Mac.zip**); each contains only its own system's setup files, so the steps below for the other system won't match the files in your copy.

Unzip this folder somewhere permanent and don't run it from inside the zip. On Windows that could be `C:\Tools\Hunter`; on a Mac, your home folder or Documents.

**Windows:** double-click **setup.bat**.
- It installs Python, ffmpeg and Deno through winget if they're missing, then the app's libraries.
- It installs the Hunter Bridge into Premiere and puts a **Hunter** shortcut on your desktop and in the Start menu.

**Mac:** right-click **setup.command** → **Open**. The first time, macOS asks whether you're sure; that's normal for downloaded scripts.
- It installs Homebrew if needed (it asks for your Mac password), then Python, ffmpeg and Deno, then the app's libraries.
- It installs the Hunter Bridge into Premiere and builds **Hunter.app** in the Applications folder inside your home folder.
- The first time Hunter opens, macOS asks to let it use **Accessibility**. Allow it. That's what lets ⌘V in Premiere paste Hunter's clip. If you missed the prompt: **System Settings → Privacy & Security → Accessibility → turn on Hunter**, then reopen Hunter.

Restart Premiere once after setup so it loads the bridge.

## Using it

1. Get a link in:
   - **Copy it anywhere.** With **WATCH CLIPBOARD** on (the default), Hunter starts looking it up straight away, like JDownloader's LinkGrabber. If Hunter is in the background, a **Prey Detected!** notice pops up in the corner (Mac: top right). Click it and Hunter comes to the front with the link already hunted. If Hunter is already in front, the link just goes into the bar.
   - **Or type/paste it into the bar** and press **HUNT** (or Enter).
   - When Hunter finds something it can download, **Fresh meat!** appears under the thumbnail. You don't have to HUNT first if you just want the whole video: **Go for the Kill** looks it up itself.
2. Choose **Video** or **Audio only**. Quality defaults to the best available.
3. Press **Go for the Kill**. That downloads the whole video.
   - You can start another while the first is still going. Up to three run at once.
   - Each download is a row under **[06] DOWNLOADS**, with columns for the **file**, its **destination** folder, **size**, a **progress** bar, and **ETA** while downloading or the **time and date it finished** once done. Hover over a destination to see the full path. Right-click a row to abort, retry or remove it.
   - The window rearranges itself as you resize it: [03] and [05] stack on narrow windows, the header graph shrinks to fit, and the download list takes up any extra room.
   - The graph at the top right shows your total download speed, with the number next to it.

### Only part of the video

Click **[+] [02] CUT** to open the player.

- **Play / scrub**: click or drag the thin **scrub bar** along the top of the timeline to move the playhead without ever touching your selection (like Premiere's time ruler); clicking the filmstrip itself moves it too. Space plays and pauses; ←/→ step a frame, Shift+←/→ a second. **|< IN** and **OUT >|** (Shift+I / Shift+O) jump to the start and end of the selected section.
- **Set the section**: drag the handles (the video shows the frame as you drag), press **I** / **O** at the playhead, or type times like `1:23.5`.
- **Several parts**: tick **MULTIPLE SECTIONS**, move the playhead and press **+ SECTION HERE**. Each part becomes its own clip.
- Close the CUT panel to go back to downloading the whole video.

### Renaming the file

Double-click the video's name (in the title field) to choose what the file is saved as. Press **Enter** to keep it or **Escape** to cancel. Clear the box to go back to the video's own title. A renamed video shows **✎** before its name. Characters Windows and macOS don't allow in file names are swapped for dashes or left out. The new name lasts until you load a different video.

## Sites without a plugin (news players and the like)

Hunter tries three things in order:

1. **Site plugins** (yt-dlp's ~1,800). If a site blocks downloaders, Hunter retries while presenting itself as Chrome, which gets past many Cloudflare-style bot checks.
2. **Look inside the page**: it scans the page for players that do have plugins, such as Brightcove, JW Player, Kaltura, YouTube and Vimeo embeds, and CTV/Bell Media video IDs. If there are several videos, a list appears under the title, with each video's title and length. Rest the mouse on **▶ VIEW PREVIEW**, at the right end of the title field (there for single videos too) or beside any entry when the list is open, to see a small muted preview of that video without selecting it. Switching between them is instant, because Hunter looks them all up in the background.
3. **Catch the stream**, the way Cat-Catch does. The page opens in a hidden, muted browser and Hunter presses play. It catches the stream the page loads, skips ads, and downloads it with the same Referer and cookies the page used.

If all three come up empty, press **SNIFF** (hover over it for a reminder: "Use if Hunting fails"). The page opens in a visible window. Log in if needed (Hunter remembers it), press play, and pick the stream from the list.

Streams with copy protection (DRM), like Netflix, Disney+, Crave and some paywalled news players, can't be downloaded by Hunter or any other downloader.

Hunter quietly fetches the latest site fixes every few days in the background (they take effect the next time you open it). **UPDATE SITE SUPPORT** at the bottom does it right away. Use **nightly** when a site that used to work suddenly breaks.

## Logins: your default browser

**[04] ACCESS → Use logins from** is set to **Default browser** out of the box. Hunter works out which browser you use (Chrome, Edge, Firefox, Brave, Opera, Vivaldi, Safari…) and borrows its logins for Instagram, Facebook and private or age-restricted videos. You can pick a specific browser instead.

- **Windows + Chrome/Edge/Brave**: these lock their saved logins so no downloader can read them. Hunter warns you when that applies. Use Firefox there, or log in once inside **SNIFF**.
- **Mac + Safari**: macOS only lets apps read Safari's logins with **Full Disk Access** (System Settings → Privacy & Security → Full Disk Access → add Hunter).
- **Mac + Chrome-family browsers**: the first time, macOS asks whether Hunter may use "Chrome Safe Storage". Click **Always Allow**.

**[04] ACCESS** also has:
- **Video password**: for password-protected videos (common on Vimeo).
- **Username / password**: your account login.
- **Embed page**: for private Vimeo videos that only play on one site.

Passwords are never saved to disk.

## Getting it into Premiere

### Paste

1. In Hunter, select a finished download and press **COPY**, or **Ctrl+C / ⌘C**. The highlight blinks to show it was copied. Ctrl+C only copies a clip when one is selected in the download list and no text is selected anywhere else; with text selected, it copies the text as usual.
2. In Premiere:
   - **Ctrl+V** (Mac: **⌘V**) imports it into the **selected bin**.
   - **Ctrl+Shift+V** (Mac: **⌘⇧V**) **ripple-inserts** it on the **timeline at the playhead**. Everything after the playhead slides over; nothing is overwritten.
   - You can swap which key does which under **[05] DESTINATION**.

The file is moved into the **Downloaded Media** folder next to the project first. A small message near your mouse confirms what happened. The **bridge:** line under [05] DESTINATION shows whether Premiere is linked.

Hunter only steps in when Premiere is in front **and** Hunter's clip is on the clipboard. Any other paste is left alone.

If pasting does nothing, open **Window → Extensions (Legacy) → Hunter Bridge** in Premiere once (older versions: **Window → Extensions**).

### Drag and drop

You can also drag a finished row from **[06] DOWNLOADS** into a bin or onto the timeline.

### Where files go

1. **LIVE / OPEN**: the project open in Premiere right now.
2. **RECENT**: otherwise, the most recently opened or edited `.prproj`. Hunter finds it from Premiere's recent-projects list and a quick scan of your usual folders and external drives. It scans when it opens, every 10 minutes, and whenever you hunt a new link. Newly found projects are added to the list, but the destination you're on never changes by itself once you've started hunting.
3. **BROWSE…**: pick any folder yourself. That lasts until you close Hunter: next time it starts on the most recent Premiere project again. Folders you've browsed to stay in the list as **FOLDER** entries, so you can pick them again quickly.

## DaVinci Resolve

Hunter works with Resolve too. Nothing to install; it notices when Resolve is running.

**Where files go.** Set **[05] DESTINATION → editor** to **DAVINCI RESOLVE**. The target list then shows your Resolve projects: **LIVE** (Studio, asked Resolve directly), **OPEN** (free version: the project saved most recently) or **RECENT**. Resolve keeps projects inside its own database, not as folders you can see, so each project gets a **project folder of its own, named after it**. Downloads go in its **Downloaded Media** subfolder:
- By default the project folder sits next to the project's footage. If your footage is in a shared folder like `D:\Resolve Media`, downloads for "Wolf Doc" go to `D:\Resolve Media\Wolf Doc\Downloaded Media`, and each project stays separate. If the footage is already in a folder named after the project (`…\Wolf Doc\Footage`), Hunter uses that folder. A project with no footage yet gets a folder in **Videos** (Mac: **Movies**) **→ DaVinci Resolve Projects**.
- **BROWSE…** picks a different folder for the selected Resolve project, until you close Hunter.

**Pasting (Resolve Studio only).** Resolve only lets other apps control it in the paid **Studio** version. Free Resolve 21.1 and later blocks outside apps completely. To switch it on in Studio: **Preferences → System → General → External scripting using: Local**, then restart Resolve. The "resolve:" line under [05] says **LINKED** when it works. Then:
- **Ctrl+V** (Mac: **⌘V**) imports the clip into the bin you have selected in the Media Pool.
- **Ctrl+Shift+V** (Mac: **⌘⇧V**) puts it **at the playhead on the first free track**. Resolve doesn't let outside apps ripple or move clips, so nothing shifts over, but nothing is overwritten either. If no timeline is open, Hunter makes one.

**Free Resolve:** drag the finished row from **[06] DOWNLOADS** into the Media Pool or timeline. Ctrl+V in Resolve stays Resolve's own paste, and Hunter shows a reminder.

Copying anything else (Ctrl+C / ⌘C) makes Hunter forget its clip, so your normal copy-paste inside Resolve and Premiere is never hijacked.

## Options worth knowing

- **If Premiere can't open it** (converter): Premiere 2025 can't import AV1, VP9/WebM, MKV or Opus, which is what YouTube serves above 1080p. A line under the title tells you whether a download will open in Premiere as is. If it won't, Hunter converts it in the same pass that merges video and audio, and keeps only the converted file.
  - **H.264 MP4** (default): uses your graphics card (NVIDIA on Windows, Apple's encoder on a Mac). Small and fast.
  - **HEVC MP4**: smaller files.
  - **ProRes 422 MOV** or **DNxHR HQ MOV**: the smoothest timeline playback, but big files. ProRes uses the hardware encoder on Apple silicon Macs.
  - **Keep original**: never convert.
- **Frame-accurate cuts** (on): sections are cut exactly at your handles. Off is instant, but a clip can start a few seconds early.
- **Audio only** defaults to WAV. M4A, MP3 and the original are also available.
- **APPEARANCE** (bottom of the window): **CHOOSE HEADER…** opens a picker inside Hunter with snow-wolf photos from Wikimedia Commons (all free to use; each shows its photographer and licence, and Appearance keeps the credit for the one you pick). **HEADER POSITION** slides the photo up or down so the wolves sit in the header. Under **TEXT**:
  - **OVERALL SIZE** scales everything (50–250%, in 1% steps: drag the slider or type an exact number).
  - The text colour and display colour sit right under it. Everything finer is in **[+] FONTS & FINE-TUNING** (closed until you open it; Hunter remembers):
  - Each kind of text has its own **FONT** and **SIZE**: **HEADINGS & BUTTONS**, **LABELS**, **DISPLAYS** (the green screens: link box, lists, menus) and **TRANSCRIPT**. Every font installed on your computer is listed, and **ADD A FONT FILE…** adds any .ttf/.otf you have (Hunter keeps its own copy). Sizes are in 1% steps on top of the overall size; the transcript's is in pixels. **DEFAULT** on a row puts just that one back. A sample line shows whatever you last changed.
  - **TRANSCRIPT SPACING** sets the space between transcript lines. The transcript uses a plain, readable font by default, and **A−** / **A+** in the TRANSCRIPT window change its size on the spot.
  - The window widens itself if bigger text needs the room. **RESET TEXT** puts every font, size and colour back.
- **Cut preview sound**: many sites (Instagram, Facebook, news players like CTV) send picture and sound as separate streams, and some only send video to players that identify themselves like a browser. The CUT player plays both streams together and keeps them in sync. A small relay inside Hunter (local to your computer only) sends each site the details it expects.
- **The red tag under the thumbnail** says *how* Hunter found the video, which helps when something goes wrong (hover over it for details):
  - **Fresh meat!**: found by Hunter's plugin for that site. The most reliable kind of find.
  - **Easy prey!**: a direct link to a video file or stream.
  - **I smell blood!**: found inside the page's own video player (no plugin for that site).
  - **The wolf must feed!**: caught while the page played. Usually fine, but check the preview; caught streams can be partial or silent.
  - **The prey escaped!**: found something, but not a whole video (a fragment, placeholder or live stream). Try SNIFF, or check [04] ACCESS if the site wants a login.
- **Logged-in-only sites (Instagram does this on and off)**: if a site refuses because you're not logged in, Hunter tries the logins of every browser on your computer it can read before giving up. If none work, it says so instead of sending you to SNIFF. Logging in to the site in Firefox is the reliable fix on Windows, since Chrome and Edge lock their logins away from other apps.

## Transcript and subtitles

- **TRANSCRIPT** (in [02] CUT) opens the video's captions in their own window beside Hunter. Captions are only fetched when you click it, so it never slows anything down otherwise.
  - **Search** what's said: every match is listed with its time, and a phrase is found even when it runs across two caption lines. Click a match (or press Enter for the next one) to jump the player there.
  - **Highlight words** to cut exactly that part: the cut is set from the start of the first line you highlighted to the end of the last one, with a hair of padding so the first word isn't clipped. With MULTIPLE SECTIONS ticked, each highlight adds a section.
  - **Click a line** (without dragging) to play from it. The line being spoken is shaded as the video plays.
  - **Language**: captions written by people are listed first, then the site's automatic ones in the video's own language (plus English/French). YouTube's dozens of machine translations are left out.
  - It works on any site that publishes captions to yt-dlp (YouTube, Vimeo, many news and lecture sites). Videos without captions say so.
- **ALSO SAVE SUBTITLES (.SRT)** in [03] OUTPUT (off unless you tick it) saves the captions next to each download as "name.en.srt", which Premiere imports as a caption track. It uses the language picked in TRANSCRIPT, otherwise the best one the video has. Cut sections get captions re-timed so they start at 0:00 with the clip. If a video has no captions, the video still downloads and the status line says why there's no .srt.

## Keyboard shortcuts

**APPEARANCE → [+] KEYBOARD SHORTCUTS** lists every shortcut: COPY CLIP (Ctrl+C / ⌘C), GO TO LINK BOX (Ctrl+L / ⌘L) and the CUT player's keys (Space, I, O, Shift+I / Shift+O to jump to the start / end, ←/→ for a frame, Shift+←/→ for a second). Click a box and press the new keys; **NONE** turns a shortcut off and **DEFAULT** puts it back. Hunter won't let two actions share the same keys and says which one already has them. **RESET SHORTCUTS** restores them all.

Error messages can be selected and copied, and the error box has a **COPY** button that copies the whole message.

## Credits and free space

Both are switches in [03] OUTPUT.

- **CHECK FREE SPACE BEFORE DOWNLOADING** (on unless you untick it): before a download starts, Hunter compares its expected size with the free space on the drive it's saving to, and asks first if it won't fit. The estimate counts only the parts you cut, room for the converted copy when Premiere needs one, what other running downloads on that drive still have to write, and keeps 1 GB spare. When a site doesn't say how big a video is, Hunter only asks if the drive is nearly full (under 2 GB).
- **KEEP A CREDITS FILE IN THE DOWNLOAD FOLDER** (off unless you tick it): each finished download is added to `Hunter credits.txt` in the folder it lands in, with its title, channel, site, upload date, link, the parts you cut and the file names. Each folder keeps its own list, so a new project folder starts a new file, and when COPY moves a clip into a project, that project's file gets the entry too. Cutting more from a video that's already listed adds to its entry rather than repeating it. It's plain text, ready to paste into a description or a sources document, and you can edit it: Hunter finds entries by their link and leaves the rest alone.

## Self-checks

**run_tests.bat** (Windows) / **run_tests.command** (Mac) runs Hunter's built-in checks in about two minutes: downloading over several connections, resuming, flaky and misbehaving servers, cancelling, file naming and duplicates, converting for Premiere (including ffmpeg failing partway), captions and subtitles. They use their own throwaway test videos and a tiny local web server, so they don't touch your settings, your downloads or the internet. Worth running after updating Hunter or if something seems off.

## Updates

- **UPDATES** (bottom right) checks GitHub for a newer Hunter. Hunter also checks quietly about once a day; when there's a new version the button turns into **UPDATE → 1.1.0** and a notice pops up once.
- Installing shows what's new, downloads the zip for your system, checks it (GitHub's checksum, the version inside, and that every file stays inside the Hunter folder), then closes Hunter, swaps the files in and reopens it, usually in a few seconds.
- Only Hunter's own files change. Your settings, downloads, logins and Python setup (.venv) stay as they are. Each replaced file is backed up first (in `.hunter-backup`), and if anything fails part-way, everything is put back and the old version reopens. If the Premiere bridge is installed and the update changes it, it's refreshed too (restart Premiere to load it). A log of each update is kept in `hunter-update.log` next to Hunter's settings.
- **UPDATE SITE SUPPORT** is separate: it updates yt-dlp, the part that knows how each website works, which changes far more often than Hunter itself.

## Publishing Hunter on GitHub (for whoever maintains it)

Hunter's updates come from the **Releases** of the repository named in `update_source.json` (currently `were-in-hell/Hunter`). The repository holds the code; each release is a version number with the two ready-to-use zips attached.

One-time setup: in the repository's **Settings → Actions → General**, allow Actions and set "Workflow permissions" to **Read and write**.

Each new version, all on the GitHub website:

1. Upload the changed files to the repository as usual, including **VERSION** with the new number (e.g. `1.1.0`).
2. Go to **Releases → Draft a new release**. Under "Choose a tag", type `v1.1.0` (a "v" plus exactly the number in VERSION) and pick "Create new tag on publish". Give it a title, write what changed in the description (people see this before installing), and press **Publish release**.
3. GitHub then runs the self-checks, builds Hunter-Windows.zip and Hunter-Mac.zip and attaches them to the release (about 3 minutes; progress is under the **Actions** tab). It stops with an error if the tag and VERSION don't match or a self-check fails. Fix it, then use **Actions → release → Run workflow** with the tag to try again.

Once the zips are attached, everyone's Hunter offers the update. To try a version yourself first, tick **"Set as a pre-release"**: pre-releases aren't offered as updates until you edit the release and untick it.

To build the zips on your own computer instead: `python make_release.py` (they land in `dist/`).

## Privacy and safety

- **Browser logins**: when Hunter borrows your browser's logins, it keeps the copy in a private folder that only your account can read, and deletes it every time Hunter opens or closes. The page-catcher's logins are handled the same way.
- **Finished files**: Hunter keeps a small record of which video and quality each download is, so it only ever reuses a file that really is the same download. If a name you chose is already taken by a different video, the new file is saved as "name (2)" instead of being skipped.
- **Timing log**: Hunter writes how long each step of hunting, sniffing, copying and pasting takes to `hunter-timing.log` next to its settings (step names and times only, no links or file names; it trims itself). It's there to measure whether changes actually make Hunter faster.
- **Interrupted downloads** resume only when the server confirms it's still the same file. If anything changed, they start over cleanly.

## Speed

- **Several connections per file**, like JDownloader: plain video files (YouTube, Vimeo, X, Reddit, Facebook, direct links) are fetched in chunks over up to 8 connections at once (4 for YouTube, which dislikes crowds). On sites that cap each connection this is often several times faster. If a site won't allow it, Hunter quietly uses the normal way.
- **Resume, not restart**: if Hunter closes or a download breaks mid-way, the next attempt picks up where it left off. The quality is part of the file name (e.g. "… 1080p.mp4"), so a different quality of the same video never reuses an old file.
- **Streaming sites** (news players, Twitch, Instagram) fetch 16 pieces at once, easing back to 8, then 4, if a site objects.
- **Downloads at once**: starts at 3, goes up to 6 when each download is held back by its site, and back down when they're just competing for your internet.
- **Previews pause for videos that are downloading** (that video's cut player, filmstrip and hover preview) so they don't compete with the download. Everything else previews as normal, and they resume when it finishes.
- Links are looked up the moment they're copied, video and audio download side by side, and files are saved straight into the project's media folder.
- **Light on older computers**: lookups you're waiting on never queue behind background work (checking Resolve, looking up other videos on a page, scanning for projects). The built-in web browser only loads when SNIFF or stream-catching first needs it. The header doesn't redraw while nothing is happening. YouTube's filmstrip uses YouTube's own preview strips instead of decoding a frame per thumbnail. With Resolve open, Hunter checks on it far less often.
- Hunter warms up the site list and your browser's logins at launch, so the first lookup is quicker. If a connection error looks like a bad IPv6 route, it retries over IPv4.

## Premiere and Resolve versions

- **Premiere Pro 2026 and 2027**: recent versions refuse to load extensions that aren't signed, even with Adobe's developer switch on. From 1.0.5 the Hunter Bridge comes signed (each release signs it with Adobe's own signing tool, separately for Windows and Mac). After updating, restart Premiere so it loads the new bridge. Adobe plans to switch this kind of extension (CEP) off by default in December 2028 and remove it in December 2029; the bridge will need rebuilding for Adobe's newer system (UXP) before then.
- **DaVinci Resolve 21.1**: Blackmagic moved scripting to Resolve Studio. That doesn't change Hunter: pasting into Resolve has always needed Studio (with Preferences → System → General → "External scripting using" set to Local), and download folders for the free version are worked out from Resolve's project files, not scripting.

## Mac notes

- **Untested on a real Mac so far.** If something misbehaves, the message under the bar or the bridge line usually says why.
- **Premiere Pro 2025 on macOS 15 (Sequoia)**: Adobe has a known bug where this combination sometimes refuses to load unsigned extensions like the Hunter Bridge. If the bridge line keeps saying "not answering" after a Premiere restart, drag-and-drop from [06] DOWNLOADS still works. Downloads also still land in the project's folder.
- The Mac version uses **⌘** wherever Windows uses **Ctrl**.

## Credits

App logo: cut out from a wolf photo supplied by the user.
Default background photo: "Timber Wolves Fighting" by Martin Cathrae, CC BY-SA 2.0 (cropped, extended and colour-graded; the adapted version is under the same license).
Fonts: Audiowide, Silkscreen, Press Start 2P (SIL Open Font License). Details are in `assets/CREDITS.txt`.

## Files

- `slice_app.py`: the window
- `slice_core.py`: downloading (yt-dlp), conversion (ffmpeg), project detection, browser detection
- `fast_dl.py`: the multi-connection, resumable downloader
- `preview_proxy.py`, `preview_popup.py`: the preview relay and hover previews
- `header_picker.py`, `settings_dialog.py`: the header picker and APPEARANCE window
- `player.py`, `timeline.py`: the CUT panel
- `jobs.py`: the download list
- `captions.py`, `transcript_window.py`: captions, the TRANSCRIPT window and .srt saving
- `tests/`: the self-checks
- `updater.py`, `update_apply.py`, `VERSION`, `update_source.json`: updates from GitHub
- `make_release.py`, `.github/workflows/release.yml`: building and publishing releases
- `perf.py`: the timing log
- `credits.py`: the credits file
- `keybinds.py`: keyboard shortcuts
- `sniffer.py`: the stream catcher
- `premiere_link.py`, `premiere_bridge/`: the Premiere bridge and the paste-key catch
- `resolve_link.py`, `resolve_helper.py`: DaVinci Resolve detection and pasting
- `theme.py`, `settings_dialog.py`: the look and the APPEARANCE window
- Windows: `setup.bat`, `Hunter.bat`, `make_shortcut.ps1`, `run_tests.bat`
- Mac: `setup.command`, `Hunter.command`, `make_mac_app.py`, `run_tests.command`

Only download material you have the rights or permission to use.
