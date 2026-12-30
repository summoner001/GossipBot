# GossipBot

RSS feed bot for SimpleX Chat with OPML support. It runs on an Android phone, in Debian inside Termux.

* [README_Installation_guide.md](README.md) - How to install Debian in Termux and setup SimpleX Chat CLI in termux
* [README_SETTINGS.md](README_SETTINGS.md) - How to setup the bot inside the gossipbot.py file
* [README_INAPP_HELP.md](README_INAPP_HELP.md) - How to interact with the bot inside the SimpleX Chat apps.

## Requirements

- Android phone with [Termux](https://f-droid.org/packages/com.termux/) (install it from F-Droid)
- A 64-bit system: `x86_64` or `aarch64`
- SimpleX Chat app on the device you want to receive articles on

## 1. Install Debian (in Termux)

```bash
pkg update && pkg upgrade -y
pkg install -y proot-distro
proot-distro install debian
proot-distro login debian
```

All following commands run **inside Debian**.

## 2. Install the dependencies

```bash
apt update && apt install -y curl ca-certificates python3 python3-websocket python3-pil nano procps
```

## 3. Install SimpleX Chat CLI

Check your architecture:

```bash
uname -m
```

| Output | File on [GitHub releases](https://github.com/simplex-chat/simplex-chat/releases) |
|---|---|
| `aarch64` | `simplex-chat-ubuntu-24_04-aarch64` |
| `x86_64` | `simplex-chat-ubuntu-24_04-x86_64` |
| anything else (e.g. `armv7l`, `armv8l`) | not supported, there is no binary for it |

This command picks the right file automatically:

```bash
curl -fL -o /usr/local/bin/simplex-chat https://github.com/simplex-chat/simplex-chat/releases/latest/download/simplex-chat-ubuntu-24_04-$(uname -m)
chmod +x /usr/local/bin/simplex-chat
```

This always downloads the latest **stable** release. To update SimpleX later, stop it, run the two commands above again and restart it.

## 4. Create the bot profile

```bash
simplex-chat
```

Enter a name for the bot, then quit with `/quit`.

## 5. Run

You need two Termux sessions. Swipe from the left edge and tap **New session** for the second one.

**Session 1** (SimpleX):

```bash
termux-wake-lock
proot-distro login debian
simplex-chat -p 5225
```

**Session 2** (bot). Before running the update command, follow the [safe update procedure](#update-the-bot-safely). If the Python packages are missing, install them:

```bash
apt install python3 python3-websocket python3-pil
```

Then this command downloads the new `gossipbot.py`, overwrites the old file, sets `DRY_RUN` to `False`, and starts the bot:

```bash
proot-distro login debian
cd ~ && curl -fsSL https://raw.githubusercontent.com/summoner001/GossipBot/refs/heads/main/gossipbot.py -o gossipbot.py && sed -i 's/^DRY_RUN = True/DRY_RUN = False/' gossipbot.py && python3 gossipbot.py
```

To start without updating:

```bash
cd ~ && python3 gossipbot.py
```

The bot prints its address (`Bot address: ...`). Open it in your SimpleX app to connect, then send `/help`.

## Update the bot safely

Always stop both running processes before updating `gossipbot.py`. A bot or SimpleX Chat process that was started from an earlier session must not be left running while files or the database are changed.

1. In the bot session, press `Ctrl+C` and wait until the bot exits.
2. In the SimpleX Chat session, press `Ctrl+C` and wait until `simplex-chat` exits.
3. Type `exit` in both Debian sessions if you want to leave Debian.
4. Open two fresh Termux sessions and start SimpleX Chat in session 1:

   ```bash
   termux-wake-lock
   proot-distro login debian
   simplex-chat -p 5225
   ```

5. In session 2, download and start the updated bot:

   ```bash
   proot-distro login debian
   cd ~
   curl -fsSL https://raw.githubusercontent.com/summoner001/GossipBot/refs/heads/main/gossipbot.py -o gossipbot.py
   sed -i 's/^DRY_RUN = True/DRY_RUN = False/' gossipbot.py
   python3 gossipbot.py
   ```

Do not run a second bot instance while the first instance is still running.

## Stop

Stop the bot and SimpleX with `Ctrl+C` in their sessions. Then type `exit` to leave Debian and release the wake lock in Termux:

```bash
termux-wake-unlock
```

## Troubleshooting

```bash
pgrep -af "gossipbot|simplex-chat"   # what is running?
pkill -f gossipbot.py                # only if Ctrl+C does not stop the bot
pkill simplex-chat                   # only if Ctrl+C does not stop SimpleX
```

- Turn off battery optimization for Termux, otherwise Android may stop the bot.
- Subscriptions are stored in `~/rssbot_data`. Do not delete this folder.

## Database and retries

By default, the bot keeps only the last successfully delivered article ID per feed. If SMP/SimpleX sending is temporarily unavailable, articles are queued and retried after restart. `MAX_PENDING_PER_FEED` in `gossipbot.py` may be any positive value; the default keeps at most 100 pending articles per feed. A value of `0` keeps every pending article until delivery. When the limit is exceeded, the oldest article is dropped. After connectivity returns, the bot sends one warning containing the number of skipped articles and then delivers the remaining queued articles. Once the pending queue drains, only the last delivered article marker remains.

An administrator can reset the database manually. Stop both the bot and SimpleX Chat with `Ctrl+C`, leave the Debian sessions, and confirm that no old `gossipbot.py` or `simplex-chat` process remains. Then run:

```bash
rm -f ~/rssbot_data/bot.db ~/rssbot_data/bot.db-wal ~/rssbot_data/bot.db-shm
```

Start SimpleX Chat and the bot again in the normal two-session order. The bot's next start automatically creates a new, empty `bot.db`. This removes all feeds, settings, article IDs, and pending articles.

After deleting the database, do not start the bot while an older process or an older database connection is still running. Re-starting both services from fresh sessions avoids reusing stale state.

## Security

- Anyone who has the bot address can connect and add feeds.
- The update command runs whatever is in this repository. Use it only if you trust it.
