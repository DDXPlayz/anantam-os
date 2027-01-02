# Runbook: from accounts to a live PA

For the setup session we do together. Each stage works on its own; stop after any stage and the system still
runs with what exists. Secrets are typed into the secret file by the founder or account holder, never pasted
into chat.

## Stage 0: try it with no accounts (2 minutes)

`.venv\Scripts\python -m app.demo`, then open http://127.0.0.1:8000/demo. Chat as the founder, tap approval
buttons, open the dashboard. Sample data only; nothing is sent anywhere.

## Stage 1: PA on your PC (10 minutes, needs only the bot token)

1. Copy `.env.example` to `.env`. Fill `TELEGRAM_BOT_TOKEN`; keep `TELEGRAM_MODE=polling`.
2. `.venv\Scripts\python -m tools.channel_setup telegram`: type your short name, then message the bot
   within 3 minutes. It writes `TEAM_IDS`, `TEAM_ROLES` and `TELEGRAM_MODE` into `.env` and sends nothing.
   (By hand instead: run the app, message the bot, and copy the id it replies with into
   `TEAM_IDS=telegram:123456=dhruva`, `TEAM_ROLES=dhruva=founder`.)
3. `.venv\Scripts\python -m app.run`, then send `help` to the bot.

`python -m tools.channel_setup check` says at any time which channels are ready (read-only calls, no tokens
printed).

To use A.R.T.H.U.R. in a team group, add the bot to the group. In BotFather, turn Group Privacy off
(/setprivacy → Disable), or reply to the bot instead. It answers only messages that start with "Arthur", and
replies privately.

Works now: reports, confirmations, reminders, decisions, notes, ideas, jobs, the morning brief, photos with
face blurring. Drafts use templates until AI keys are added.

## Arthur on a Mac, as an app (ADR-0031)

Apple silicon (M1 or newer), macOS 14 or newer. Nothing else to install.

1. Download `Arthur.dmg` from the repository's Releases page ("Arthur for Mac"), open it, drag Arthur to Applications.
2. Open Arthur from Applications. macOS blocks it the first time: click Done, then System Settings > Privacy &
   Security > **Open Anyway**.
3. Type your name, paste a free AI key if you have one, press **Start Arthur**, and choose a password.
4. Choose **Allow** when macOS asks about the microphone.

5. For posts: in Settings and keys, **Add the design pack** (the private zip) and have Google Chrome installed. For Claude:
   install Claude Code, run `claude` in Terminal, `/login` with your plan. Conversation and speech use the free keys.
6. **Check what works** there asks each service once and says what is missing (`python -m tools.ready` elsewhere).

Keys, a forgotten password, sharing with the phone and moving the data are all in the menu bar menu. The data is in
`~/Library/Application Support/Arthur/home`; a newer Arthur.dmg replaces the app and keeps it.

## Your phone, Mac and PC: one Arthur (ADR-0030)

One computer is Arthur's home and holds the data. The others connect to it, so all show the same thing at once.
Commands are for Windows; on a Mac write `.venv/bin/python` instead of `.venv\Scripts\python`.

1. On the home computer: install Arthur, install [Tailscale](https://tailscale.com/download) and sign in to it (free).
2. There, with Arthur running: `.venv\Scripts\python -m tools.share_home`. It prints Arthur's private address. The first
   time, Tailscale may ask you to switch https on: open the link it prints, allow it, run the command again.
3. Phone: install Tailscale, sign in with the same account, open `<address>/mobile`, sign in to Arthur, and use the
   browser's "Add to Home Screen".
4. Mac: install Tailscale the same way, get this repository (`git clone`), then double-click
   `scripts/desktop/Install-Arthur.command` and paste the address when it asks. If macOS refuses the double-click, run
   `bash scripts/desktop/setup-arthur-mac.sh` in Terminal. Choose **Allow** when macOS asks about the microphone.
   A second Windows PC: `scripts\desktop\Install-Arthur.cmd -Server <address>`.
5. Already installed? Use **Connect to an Arthur on another computer** in the tray or menu bar menu.

The home computer must be on; Arthur keeps it awake while it shares. `tools.share_home stop` ends sharing.

**Moving Arthur's home** (say, from the PC to the Mac). Quit Arthur on both, then:

1. Old computer: `.venv\Scripts\python -m tools.move_home pack arthur-data.zip`. Arthur won't start there any more.
2. Copy that file and `.env` to the new computer's repository folder. The file is not encrypted and holds participants'
   photos: use your own drive or network.
3. New computer: `.venv/bin/python -m tools.move_home unpack arthur-data.zip`, fix any setting it names, start Arthur, sign
   in with your password, run `tools.share_home` there, and connect the old computer to the new address.
4. When all is well, delete the zip. Changed your mind? `tools.move_home stay` on the old computer.

Moving to the server works the same way, run there as the `aos` user with Arthur stopped (stage 4).

## Stage 2: free AI keys (20 minutes)

Add any of `GROQ_API_KEY`, `GEMINI_API_KEY`, `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID`,
`OPENROUTER_API_KEY`, `CEREBRAS_API_KEY`, `MISTRAL_API_KEY`. Restart. The dashboard's "AI models" list shows
which are live. Cerebras and Mistral no longer have a lasting free API tier
(docs/research/2026-12-02-free-tier-limits.md). The optional self-hosted pool is installed on the server with
`sudo bash infra/setup-freellmapi.sh` (ADR-0006). Groq alone unlocks voice notes, captions, answers and meeting notes.

## Stage 3: Claude lane on your PC (10 minutes)

1. Generate `LANE_TOKEN` (`python -c "import secrets; print(secrets.token_urlsafe(32))"`) into the secret file.
2. `claude mcp add anantam-lane -e AOS_URL=<server url> -e LANE_TOKEN=<token> -- python <repo>\tools\claude_lane_mcp.py`
3. Schedule `tools\run_lane.ps1` at 07:40 and 21:50 (commands at the top of the script).
4. Check every AI route with one tiny call each: `.venv\Scripts\python -m app.router.check` (add `--claude` for one
   Claude call on your plan). For the Claude Agent SDK: `pip install -r requirements-claude.txt` then
   `pip install -r requirements.txt`. Never set ANTHROPIC_API_KEY: the lane refuses to run with it.
Unlocks: campaign emails, application packs, strategy, critic, building new pipelines.

## Stage 4: Oracle server (45 minutes)

1. Create the Always Free A1 instance (Ubuntu 24.04, Mumbai), add your SSH key.
2. Copy the repository to the server, then `sudo bash infra/setup-server.sh os.<your-domain>`
   (or without a domain for now: polling keeps working).
3. Edit `/etc/anantam/aos.env` (the same values as your `.env`, plus `DASHBOARD_SECRET`, `PUBLIC_BASE_URL`).
4. `sudo systemctl restart aos && curl -s http://127.0.0.1:8000/health`
4a. Accounts (ADR-0012): `sudo -u aos /opt/anantam/.venv/bin/python -m app.identity.admin founder <you> "<Your name>"`
   prints a one-time link (24 h). Open it, choose a password, save the recovery codes, add a passkey.
   Optional face sign-in: `python -m app.identity.face_models` once (downloads two small OpenCV models), and
   add `IDENTITY_KEY=$(python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())")` to
   aos.env. Passkeys need the real domain over https (PUBLIC_BASE_URL); `localhost` works for testing.
5. With the domain: set `TELEGRAM_MODE=webhook` and `TELEGRAM_WEBHOOK_SECRET`, restart, then
   `sudo -u aos /opt/anantam/.venv/bin/python -m tools.set_webhook`.
6. Stop the PC copy so only one PA answers: in `desktop\arthur-desktop.json` set `aosUrl` to the server's https
   address (or set `ARTHUR_SERVER_URL`); the tray app then starts no server on the PC. As a safety net a PC copy
   in polling mode stops polling by itself when the server's webhook is set or Telegram reports a conflict, and
   two servers can't run on one machine (a lock file next to the database).
7. Optional, so the Claude lane runs without your PC: install Claude Code on the server for a normal (non-root)
   user, run `claude login` there yourself, add the `anantam-lane` connector with `AOS_URL=http://127.0.0.1:8000`,
   and add the two cron lines at the top of `tools/run_lane.sh`. Allowed under your plan
   (docs/research/2026-12-05-claude-lane-on-server.md); it shares your plan's limits, so each run is capped.

Moving your PC's data: quit Arthur on the PC, `.venv\Scripts\python -m tools.move_home pack arthur-data.zip`, `scp` it to the
server as `/tmp/arthur-data.zip`, and there: `sudo systemctl stop aos && sudo chown aos /tmp/arthur-data.zip`, then in
`/opt/anantam`: `sudo -u aos .venv/bin/python -m tools.move_home unpack /tmp/arthur-data.zip && sudo systemctl start aos`.
That carries accounts, photos and media as well as the main database. Delete the zip on both sides afterwards.

Updating the server later: `cd ~/anantam-os && git pull && sudo bash infra/deploy.sh`. It runs the tests first
(nothing changes if they fail), backs up every state store, keeps the running code, restarts, and puts the old code
back by itself if `/health` does not answer within a minute. `sudo bash infra/deploy.sh --rollback` goes back
by hand. Rehearsed on Ubuntu 24.04 (5 Dec): a good update, an update that crashes at start (rolled back), failing
tests (stopped before any change), and a manual rollback.

Backups and restore (infra/backup.sh, infra/restore.sh). Every night at 03:17 India time (21:47 UTC), and before
every deploy, `aos-backup` saves one set in `/var/lib/anantam/backups/<stamp>-<label>/`: the main database, the
accounts database (`identity.sqlite`: passwords, passkeys, face templates, audit), the studio library database
(consistent copies taken while Arthur runs), and the data folder with media and the photo library (unchanged files
are shared between sets, so a set costs only what changed). Sets are kept 14 days, never fewer than the newest 3.
Logs: `journalctl -t aos-backup`. Off-site: install rclone, run `sudo -u aos rclone config` to add a remote, and put
`BACKUP_REMOTE=<remote>:<bucket>` in the secret file; without it every run warns that backups are on-server only.
To restore: `sudo aos-restore` lists the sets, `sudo aos-restore <set>` (or `latest`) checks the set, stops Arthur,
saves what is there now as a `pre-restore` set, puts the set back, starts Arthur and waits for `/health`.

Rehearsed on 5 Dec 2026 in a fresh Ubuntu 24.04 machine without a domain: the script installs everything, the
service user starts the app, `/health` answers, the nightly backup works, and a hard kill followed by a restart
keeps the database. Not rehearsed: Caddy and certificates (needs the domain), systemd itself, and an ARM machine.

## Stage 5: outreach domain and mailboxes (about 45 minutes)

1. Buy a second domain only for outreach (e.g. anantam.in if the main one is anantam.org) and redirect it to
   the main website. Cold email from it can never hurt the main domain's reputation.
2. Create 2-3 mailboxes on it with Google Workspace or Zoho Mail (e.g. hello@, partnerships@, grants@).
3. In the domain's DNS add the records the provider gives: SPF, DKIM, and a DMARC record (start with
   `v=DMARC1; p=none; rua=mailto:<a mailbox>`). Check them with the provider's checker before sending.
4. Secret file: `OUTREACH_EMAIL` + `OUTREACH_APP_PASSWORD` (first mailbox), `OUTREACH_MAILBOXES` (the others,
   `address:app_password` comma-separated), the provider's servers in `OUTREACH_SMTP_HOST` / `OUTREACH_IMAP_HOST`
   (Zoho India: smtp.zoho.in / imap.zoho.in; Google: the defaults), and `FOUNDER_EMAIL`.
5. The growth engine proposes its first mandates as soon as the mailboxes exist. Each mailbox warms up from
   20 emails a day, adding 10 a day up to 100. Nothing is sent until you approve a mandate and its first pitch.

## Stage 6: Instagram, Facebook, YouTube, LinkedIn, X (after the branding talk)

- Meta apps made now use **Unified login** (docs/research/2026-12-25-instagram-unified-login.md): in the app, "Manage
  messaging & content on Instagram" > "API setup with Unified login", add the account as a tester, accept the invite on
  Instagram, then Generate token. Same settings: `IG_USER_ID`, `IG_ACCESS_TOKEN`, `IG_LOGIN=facebook`.
- Instagram the older way (professional account connected to the Facebook Page, and a Meta app with **Facebook Login**:
  `instagram_basic`, `instagram_content_publish`, `pages_manage_posts`, `pages_read_engagement`): `IG_USER_ID`,
  `IG_ACCESS_TOKEN`, `IG_LOGIN=facebook`. Facebook Login is what lets reels go out with a trending sound
  attached automatically (Instagram Audio API, June 2026).
- Facebook Page, from the same Meta app: `FB_PAGE_ID`, `FB_PAGE_TOKEN` (a long-lived Page token).
- YouTube: a Google Cloud project with the YouTube Data API, an OAuth client, and a refresh token for the
  channel: `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`. Apply for Google's free API
  audit the same day. Until it passes, Shorts upload private and the social lead gets a one-tap job to make
  them public. Then set `YOUTUBE_AUDITED=1`.
- Buffer (free plan) with the LinkedIn page and X connected: `BUFFER_API_KEY`, `SOCIAL_EXTRA_CHANNELS=linkedin,x`.
Until then every approved post arrives as a 2-minute guided job for the social media lead.

## Stage 7: WhatsApp (after the SIM)

`WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET`; webhook URL
`https://<domain>/webhooks/whatsapp`. Add your WhatsApp number to `TEAM_IDS` (e.g. `whatsapp:9199...=dhruva`).
In WhatsApp Manager create a utility template, e.g. `anantam_updates`: "You have new updates from Anantam.
Reply to see them." Put its name in `WHATSAPP_NUDGE_TEMPLATE`. WhatsApp only allows free-form messages within
24 hours of your last message; outside that, the PA sends this template once a day and delivers everything
queued when you reply. Telegram has no such limit, so the PA prefers it when both are set up.
Run `python -m tools.channel_setup check` afterwards: it confirms the token and phone number id with Meta
and names anything still missing.

## Stage 8 (optional): local AI for children's data

Text that includes children's details is only ever processed on Anantam's own machines. Without a local model
those jobs simply wait. To run them:
- Server: install Ollama on the Oracle machine, `ollama pull qwen2.5:3b`, set `CORE_CPU_URL=http://127.0.0.1:11434/v1`.
- PC (faster): run Ollama on your PC, `ollama pull qwen2.5:7b`, and set `WORKER_URL` to your PC's Tailscale
  address, e.g. `http://100.x.y.z:11434/v1` (Tailscale keeps it private). It's used only while your PC is on.
Public addresses are refused by the code.
- Memory by meaning (ADR-0030): on the same Ollama, `ollama pull nomic-embed-text` (about 270 MB). Arthur then
  finds records by what they mean, not only by their words, and session reports are indexed on your own machine
  only. Nothing else to set: `EMBED_MODEL_CORE_CPU` changes the model (everything is indexed again). Say
  "memory status" to see how many records are indexed and what waits. Without it, recall uses words only.
- Voice notes: with Whisper running on the PC (`WHISPER_URL=http://127.0.0.1:8001`), set `VOICE_NOTES_LOCAL=1` and
  recordings never go to a cloud provider. When the PC is off, Arthur asks people to type.

## Brand words and past work (ADR-0017)

- Fill in `ORG_NAME`, `ORG_ABOUT`, `ORG_SHORT`, `ORG_HASHTAGS` and `INSTAGRAM_HANDLE` in `.env` once the brand is
  settled, then restart. Until then every department uses neutral wording.
- Put the private history file under `data/track-record/` (git ignores it) and set `TRACK_RECORD_PATH`. In chat say
  `track record`, remove anything wrong with `drop from track record: 3b`, then `confirm track record`.

## Reading pages and looking things up (ADR-0024)

1. Run Install-Arthur again (or `pip install -r requirements.txt`): the page reader is a new package, about 100 MB.
2. In Telegram or WhatsApp, send a photo with "read this", or a PDF. On the screens, use the **PAGE** button.
3. "What's the weather" means `HOME_CITY` in `.env`. `LIVE_LOOKUPS=0` switches weather, news and the rest off.
4. For handwriting and Hindi, set up the local vision model (`WORKER_URL`, `MODEL_PC_VISION`).

## The Social Studio and the photo drive (ADR-0018, ADR-0020)

1. `pip install -r requirements.txt` again: iPhone photos (HEIC) need one more package.
2. Install the design pipeline (a private zip, never committed):
   `python -m tools.social_pipeline install D:\Downloads\anantam-social-pipeline-2.1.0.zip`. It checks for Chrome or Edge.
3. Choose where photos live, for example `PHOTO_LIBRARY_DIR=D:\Anantam Photos`, and restart. Open **Social Studio**, then
   **Photos**, and drop photos, a folder or a zip. You can close the page while they are sorted.
4. Files copied into the library's `drop-here` folder are added too. A synced Google Drive or OneDrive folder works:
   list it in `PHOTO_INBOX_DIRS`.
5. Better face finding (recommended before any post): `python -m app.identity.face_models`.
6. Descriptions and kinds of photo, on your own computer only: in Ollama `ollama pull qwen3-vl:4b`, and set
   `WORKER_URL=http://127.0.0.1:11434/v1`.
7. The Claude designer needs `requirements-claude.txt` and Claude Code signed in (Stage 3). Two designs a day by default.

8. **Designs** shows every design the pipeline has: draw one post in all of them, then keep or drop each. Say what you
   think of a post under **What do you think of the design?** and the next ones take it into account.
9. In chat: "make a post about ...", "make a reel from yesterday's session", "make a photo dump of the robotics day",
   "write me a caption for the last session". Reels and photo dumps wait in the studio for you to look at.

10. Every post is thought through first (ADR-0032): the first line under a draft's checks is the idea, why it was chosen and
   what else was considered. If it says no idea was thought up, no writing model was free.
11. A critic then attacks that idea two or three times and it is fixed before it is drawn (ADR-0033). The checks say what was
   fixed, or what is still wrong.
12. When a post keeps one of its messages small, Arthur asks for a follow-up post: once the first is approved it drafts the next
   one a day ahead, plans its time and sends it for approval. Say "follow-up posts" for the list, "drop the follow-up" to stop.
13. **Upload a design** is for posts people made themselves (ADR-0034): pictures or a video, a caption and a time. You
    approve each one. To let a designer in: **Team & Access**, invite them with the role **designer**. They see posts and
    their own uploads, never the photo library.
14. **Schedule** shows every post that is coming, from Arthur or the team. **Change time** moves one, also after you have
    approved it.

The **Setup** tab says what is on, what is off, and how to turn it on. Back up the photo folder like any other: Arthur
keeps no second copy.

## Asking for work, goals and memory (ADR-0019)

- Ask in your own words: "find us sponsors", "write an email to Asha at Acme about the kits", "critique our pitch". Arthur
  answers with a number. `work` lists what is under way; `W12`, `retry W12` and `cancel W12` do what they say.
- "Increase our visibility over the next month" starts a goal; `goal: ...` starts one in any words. The steps are chosen
  for it (ADR-0025): from your words at once, then by the strategist's plan. `goals`, `G1`, `stop G1`,
  `add grants to G1`, `skip W3`. Say "no press" in the goal and there is none. If a step fails the rest wait: `retry W3`
  or `skip W3`. A plan no AI has written after 6 hours is passed over, and the steps go on.
- `remember: ...` is followed by every department. `what do you remember` lists it, `forget 2` takes one back.
- `python -m tools.voice_check` checks the voice and listening servers on the PC against each other.
- No Telegram linked? Messages wait under Operations on the screen, or say `notices`.

## Everyday talk (ADR-0021)

- Reminders: "remind me in 20 minutes to ...", "every Monday at 9 remind me to ...", `reminders`, `cancel reminder 1`,
  "move reminder 1 to 6pm". Your own list: "add ... to my list", `my list`, `done 1`.
- Put right: "actually it was 45 kids", "make it shorter", "post it on Friday at 6pm" (the newest draft).
- Ask: "what do I have today", "how many kids have we reached", "who is on the team", "any replies".
- Pass on: "ask Asha to print the posters by Friday". You hear back when it is done.
- `health` also lists what is not connected yet.

## Every day it just runs

Morning brief 08:17 · outreach (one send, growth_daily) 10:41 · reminders 18:43 · inbox every 20 min · photos every 2 min · reels every
3 min · weekly: lead scout Tue, opportunity scout Wed, social report Mon, strategy and founder report Sun,
critic first Saturday of the month. Backups nightly at 03:17 India time (21:47 UTC) on the server.
