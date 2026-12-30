# GossipBot in-app help

This guide explains the commands and behavior available from within SimpleX Chat.

## Chat commands

The command menu is configured by `BOT_COMMANDS` in `gossipbot.py`.

| Command | What it does |
|---|---|
| `/sub <link> [name] [rss\|website\|alert]` | Subscribes to an RSS/Atom feed or website feed. The optional name is the label shown in `/list`. |
| `/sub <ID> [rss\|website\|alert]` | Changes the text mode of an existing subscription. |
| `/unsub <ID>` | Removes a subscription, its remembered article IDs, and its feed-level whitelist/blacklist settings. |
| `/unsub ALL` | Removes every subscription in the current chat, including remembered article IDs and feed-level whitelist/blacklist settings. Global whitelist/blacklist keywords are kept. |
| `/list` | Lists subscriptions, IDs, modes, and keyword settings for the current chat. |
| `/rename <ID> <name>` | Changes the displayed name of a subscription. |
| `/whitelist [ID] "keywords"` | Sends only articles matching at least one keyword. With no ID, it applies globally all feeds. |
| `/blacklist [ID] "keywords"` | Skips articles matching at least one keyword. With no ID, it applies globally to all feeds. |
| `/whitelist [ID] remove` | Clears the whitelist at feed level. With no ID, it applies globally to all feeds. |
| `/blacklist [ID] remove` | Clears the blacklist at feed level. With no ID, it applies globally to all feeds. |
| `/feeder <ID> ogimages\|altid on\|off` | Enables or disables a feeder option for one feed. |
| `/import` | Explains how to attach and import an OPML file. |
| `/export` | Creates an OPML file containing the current chat's subscriptions and keyword settings. |
| `/clearall` | Deletes all data for the current chat: subscriptions, remembered article IDs, folders, and global whitelist/blacklist keywords. Other chats are not affected. |
| `/new` | Generates a one-time SimpleX link for a separate new chat. |
| `/help` | Displays the built-in bot help. |

`/unsub ALL` replies that the feed list is empty and explains that global whitelist/blacklist keywords remain. Use `/clearall` to remove all data for only the current chat. The SQLite database file remains on disk, but the chat's stored rows are deleted.

## Subscription modes

The final optional mode in `/sub` controls where article text comes from:

- **RSS** (or empty): use the title, description, and links supplied by the feed.
- **website**: open the article URL and extract the main article text.
- **alert**: send a compact alert containing title, source, date, and link, without article body text.

`website` and `alert` cannot be used together. Run `/sub` again with the same URL and a different mode to change it.

## Feed options

- `ogimages`: if the feed item itself has no picture, try the website's preview/Open Graph image.
- `altid`: identify articles using both link and title. This is useful for feeds that reuse or repeat item IDs.

## Whitelist and blacklist matching

Keywords are comma-separated. Matching is case-insensitive and considers the article title, tags, and body text.

- A whitelist is inclusive: an article must match at least one whitelist keyword.
- A blacklist is exclusive: an article is skipped if it matches at least one blacklist keyword.
- Feed-level settings and global chat settings are combined.

## Importing and exporting

`/import` tells you to attach an `.opml` file. The bot imports the subscriptions and supported keyword settings from the file into the current SimpleX chat.

`/export` creates an OPML file containing the current chat's subscriptions and supported keyword settings. Export is unavailable while the bot is in dry-run mode.

## Separate chats

Each SimpleX chat has its own subscriptions and article history. `/new` generates a one-time link for another separate chat.

Anyone who obtains the bot's address or a valid invitation may be able to connect and create subscriptions, so keep the bot address and links private.
