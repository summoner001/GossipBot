# GossipBot Python settings

This guide explains the values in the `# ---------------- Settings ----------------` block near the top of `gossipbot.py`.

Edit the values with a text editor, save the file, stop the bot, and start it again. Changes in this file do not take effect until the bot is restarted.

| Setting | Default | Meaning |
|---|---:|---|
| `DRY_RUN` | `True` | `True` prints outgoing messages and disables saving/real sending. Set to `False` for normal operation. |
| `WS_URL` | `ws://127.0.0.1:5225` | WebSocket address of the local SimpleX Chat CLI. Change it only if SimpleX uses another address or port. |
| `DATA_DIR` | `~/rssbot_data` | Folder for the SQLite database, OPML imports/exports, and downloaded images. The default is calculated next to `gossipbot.py`. |
| `FIRST_ITEMS` | `2` | Number of newest articles sent immediately for a newly subscribed feed. |
| `FEED_CHECK_SECONDS` | `900` | Minimum interval between checks of the same feed. `900` means 15 minutes. |
| `MAX_FEEDS_PER_CHAT` | `100` | Maximum number of feeds one SimpleX chat can subscribe to. |
| `MAX_SEEN_PER_FEED` | `1` | Maximum delivered article IDs retained per feed. `0` disables pruning. |
| `MAX_PENDING_PER_FEED` | `100` | Maximum articles queued for retry per feed. `0` keeps every pending article until delivery. |
| `MAX_MESSAGE_CHARS` | `4000` | Target maximum characters in one message before splitting. |
| `MAX_PARTS` | `15` | Maximum number of parts generated for one article. Extra content is replaced by `[...]`. |
| `MAX_DOWNLOAD_BYTES` | `5_000_000` | Maximum downloaded response size for feeds, websites, and OPML files (about 5 MB). |
| `MAX_IMAGES` | `4` | Maximum pictures collected from or attached to one article. |
| `IMAGE_KEEP_SECONDS` | `172800` | Time downloaded images are kept before cleanup (default: 2 days). |
| `ALERT_WORDS` | `5` | Number of words used to build an alert title when a feed item has no title. |

`BOT_COMMANDS` is not a numeric setting. It defines the labels and command templates shown in SimpleX Chat's command menu.

## Changing the fetch interval

`FEED_CHECK_SECONDS` controls the minimum interval between checks of the same feed. For example:

```python
FEED_CHECK_SECONDS = 300
```

checks feeds at least every 5 minutes.

The bot checks at most one due feed per loop iteration. With many subscriptions, the time between checks of an individual feed can therefore be longer than the configured interval. The value is a per-feed minimum, not an exact scheduler.

After changing the setting, restart the bot:

```bash
Ctrl+C
python3 gossipbot.py
```

Do not choose an unnecessarily small interval. Every check downloads the feed, and overly frequent checks can overload both the source server and the phone.

## How fetching works

The bot keeps a `next_check` time for every feed in its SQLite database. When that time is due, the bot downloads the feed and compares article identifiers against the `seen` table.

Articles already seen are ignored. New articles are filtered, formatted, split into messages if needed, and sent to the chat that owns the subscription.

New articles are first stored in the `pending_articles` table. If sending fails because SimpleX Chat or SMP is unavailable, the article remains queued and is retried after restart. Successfully delivered IDs are stored in `seen`, with only the newest `MAX_SEEN_PER_FEED` IDs retained per feed. The default is `1`, so only the last delivered article remains as a marker. When `MAX_PENDING_PER_FEED` is greater than zero, the oldest queued article is removed when the per-feed limit is exceeded. The operator can set any positive limit, or `0` to retain every queued article until delivery. Dropped-article counts are remembered per feed and, after connectivity returns, the bot sends one warning before retrying the oldest remaining article. The warning advises increasing `MAX_PENDING_PER_FEED` to avoid missing articles during an outage. After a pending queue has drained, only the last delivered marker remains. The bot cannot fetch articles while it or its Internet connection is down, so feed sources must still retain articles for a later check.

For a fresh subscription, the feed is marked so that only `FIRST_ITEMS` newest articles are sent initially. Later checks send only newly encountered articles.

Changing `FEED_CHECK_SECONDS` does not instantly rewrite every feed's existing schedule. A feed uses the new interval when it is checked again and its `next_check` time is assigned.

The bot checks ready SimpleX chats approximately every 30 seconds. Feed errors are stored in the database and printed to the terminal; the feed is retried according to its scheduled check.

Feed cleanup does not change `FEED_CHECK_SECONDS`: `/unsub ALL` removes all subscriptions in the current chat, while `/clearall` also removes that chat's global keyword settings and folders. Neither command affects another chat.

## Data and privacy

Subscriptions and seen article IDs are stored in `rssbot_data/bot.db`. OPML imports are stored temporarily under `rssbot_data/in`, exports under `rssbot_data/out`, and downloaded pictures under `rssbot_data/img`.

Do not delete `rssbot_data` unless you intend to lose subscriptions and article history.

To keep the journal bounded on a systemd host, an administrator may optionally create `/etc/systemd/journald.conf.d/gossipbot.conf` with a host-wide limit such as:

```ini
[Journal]
SystemMaxUse=100M
```

Then run `sudo systemctl restart systemd-journald`. This is not enabled by GossipBot and is not a replacement for the bot's database limits.
