# GossipBot

GossipBot is a multi-user RSS/Atom and website-article bot for SimpleX Chat. It stores each chat's subscriptions separately, can download full articles from websites, and can import/export subscriptions as OPML.

## Requirements

- Android with [Termux](https://f-droid.org/packages/com.termux/) installed from F-Droid
- A 64-bit device: `x86_64` or `aarch64`
- Debian running in Termux through `proot-distro`
- SimpleX Chat CLI and the SimpleX Chat app
- Python 3
- `python3-websocket`
- `python3-pil` is optional, but enables article pictures; without it pictures are sent as links

## Installation

Run these commands in Termux:

```bash
pkg update && pkg upgrade -y
pkg install -y proot-distro
proot-distro install debian
proot-distro login debian
```

Inside Debian, install the required packages:

```bash
apt update
apt install -y curl ca-certificates python3 python3-websocket python3-pil nano procps
```

Check the architecture:

```bash
uname -m
```

Install the matching SimpleX Chat CLI release:

| Architecture | Binary |
|---|---|
| `aarch64` | `simplex-chat-ubuntu-24_04-aarch64` |
| `x86_64` | `simplex-chat-ubuntu-24_04-x86_64` |
| anything else | unsupported |

The following command selects the binary automatically:

```bash
curl -fL -o /usr/local/bin/simplex-chat \
  https://github.com/simplex-chat/simplex-chat/releases/latest/download/simplex-chat-ubuntu-24_04-$(uname -m)
chmod +x /usr/local/bin/simplex-chat
```

Create the bot profile:

```bash
simplex-chat
```

Enter a name for the bot, then leave it with `/quit`.

## Running the bot

The bot needs two Termux sessions.

In session 1, keep SimpleX Chat running:

```bash
termux-wake-lock
proot-distro login debian
simplex-chat -p 5225
```

Before running the commands below, follow the [safe update procedure](#updating-the-bot-safely). In session 2, download and start the bot:

```bash
proot-distro login debian
cd ~
curl -fsSL https://raw.githubusercontent.com/summoner001/GossipBot/refs/heads/main/gossipbot.py -o gossipbot.py
sed -i 's/^DRY_RUN = True/DRY_RUN = False/' gossipbot.py
python3 gossipbot.py
```

The first run is deliberately a dry run in the source file. In a dry run, the bot prints outgoing messages and does not save subscriptions or send real messages. The commands above switch it to normal operation before starting it.

## Updating the bot safely

Always stop both running processes before updating `gossipbot.py`. Do not replace the script or database while an older bot or SimpleX Chat process is still running.

1. In the bot session, press `Ctrl+C` and wait until the bot exits.
2. In the SimpleX Chat session, press `Ctrl+C` and wait until `simplex-chat` exits.
3. Leave Debian with `exit` in both sessions.
4. Open two fresh Termux sessions.
5. Start SimpleX Chat in session 1:

   ```bash
   termux-wake-lock
   proot-distro login debian
   simplex-chat -p 5225
   ```

6. In session 2, download and start the updated bot:

   ```bash
   proot-distro login debian
   cd ~
   curl -fsSL https://raw.githubusercontent.com/summoner001/GossipBot/refs/heads/main/gossipbot.py -o gossipbot.py
   sed -i 's/^DRY_RUN = True/DRY_RUN = False/' gossipbot.py
   python3 gossipbot.py
   ```

Do not start a second bot instance while the first instance is still running.

To start an already downloaded bot without updating:

```bash
cd ~
python3 gossipbot.py
```

The bot prints `Bot address: ...`. Open that address in SimpleX Chat, connect to the bot, and send `/help`.

Stop the bot and SimpleX Chat with `Ctrl+C`. Then exit Debian and release the Termux wake lock:

```bash
exit
termux-wake-unlock
```

## Detailed help

- [Python settings and fetch behavior](README_SETTINGS.md)
- [SimpleX Chat commands and in-app behavior](README_INAPP_HELP.md)

## Data and privacy

Subscriptions and seen article IDs are stored in the `rssbot_data/bot.db` SQLite database. OPML imports are stored temporarily under `rssbot_data/in`, exports under `rssbot_data/out`, and downloaded pictures under `rssbot_data/img`.

Do not delete `rssbot_data` unless you intend to lose subscriptions and article history. Keep the database and the bot address private. Anyone who obtains the bot address may be able to connect and create subscriptions.

The bot keeps only the last successfully delivered article ID per feed by default. It queues articles for retry if SimpleX/SMP sending fails. `MAX_PENDING_PER_FEED` can be any positive value; the default is 100 pending articles per feed. Setting it to `0` keeps every pending article until delivery. When the limit is exceeded, the oldest queued article is dropped and, after connectivity returns, the bot sends one warning stating how many articles were skipped before delivering the remaining queued articles. After the queue drains, only the last delivered article marker remains.

To delete the database safely, stop both the bot and SimpleX Chat with `Ctrl+C`, leave both Debian sessions, and confirm that no old `gossipbot.py` or `simplex-chat` process remains. Then remove the database files:

```bash
rm -f ~/rssbot_data/bot.db ~/rssbot_data/bot.db-wal ~/rssbot_data/bot.db-shm
```

Start SimpleX Chat and the bot again in the normal two-session order. The bot's next start automatically creates a new, empty `bot.db`. This removes all feeds, settings, article IDs, and pending articles. Do not start the bot again until every older process and database connection has stopped.

Feed downloads are restricted to public HTTP(S) addresses. The bot rejects private, loopback, link-local, multicast, and other non-global addresses to avoid using the bot as a tool for reaching the phone or a local network.

## Troubleshooting

Check which processes are running:

```bash
pgrep -af "gossipbot|simplex-chat"
```

If `Ctrl+C` does not stop the bot or SimpleX Chat:

```bash
pkill -f gossipbot.py
pkill simplex-chat
```

- If the bot says it cannot connect, make sure `simplex-chat -p 5225` is running in the other session.
- If no messages are sent, verify `DRY_RUN = False`.
- If images are sent as links, install `python3-pil` and restart the bot.
- If Android stops the bot, disable battery optimization for Termux and keep the Termux wake lock enabled.
- If a feed fails, inspect the terminal error and verify that the feed URL is reachable from the Debian environment.
- If a feed is slow or unreliable, increase `FEED_CHECK_SECONDS` rather than repeatedly starting multiple bot instances.
