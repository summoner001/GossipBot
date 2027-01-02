#!/usr/bin/env python
"""gossipbot: a multi-user RSS bot for SimpleX Chat.

HOW TO RUN (Termux):
  1. apt install python3 python3-websocket python3-pil
  2. Session 1: simplex-chat -p 5225     Session 2: python gossipbot.py
  3. The first run is a test (DRY_RUN): it only prints, nothing is sent or saved.
  4. Set DRY_RUN = False below, run again, then send /help to the bot.

ASSUMPTIONS:
  - Every chat (contact) has its own feeds. Without python3-pil images are sent as links.
  - A new subscription sends the latest FIRST_ITEMS articles, then only new ones.
  - "Full article" is a simple text extraction, it does not work on every site.
  - Data stays in the rssbot_data folder, so earlier subscriptions are kept.
"""

import base64

import gzip
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import sqlite3
import time
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse
from xml.sax.saxutils import quoteattr

try:
    import websocket
except ImportError:
    raise SystemExit("Missing package. Run: apt install python3-websocket")

try:
    from PIL import Image
except ImportError:
    Image = None
    print("Pillow is not installed, images are sent as links. Run: apt install python3-pil")

# ---------------- Settings ----------------
DRY_RUN = True                  # Test mode: sends no messages and does not write a persistent database.
WS_URL = "ws://127.0.0.1:5225"  # SimpleX Chat WebSocket connection address.
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rssbot_data")  # Database and image directory; must not contain spaces.
FIRST_ITEMS = 2                 # Number of items sent initially when subscribing to a new feed.
FEED_CHECK_SECONDS = 900        # Seconds to wait before checking a feed again.
MAX_FEEDS_PER_CHAT = 100        # Maximum number of feeds that one chat can subscribe to.
MAX_ARTICLE_KEYS_PER_FEED = 2000  # Maximum duplicate-detection keys stored per feed.
ARTICLE_KEY_RETENTION_DAYS = 90  # Number of days duplicate-detection keys are retained.
MAX_PENDING_PER_FEED = 100      # Maximum queued articles per feed; 0 keeps pending articles without a limit.
MAX_MESSAGE_CHARS = 4000        # Maximum character count in one message.
MAX_PARTS = 15                  # Maximum number of message parts used to split one article.
MAX_DOWNLOAD_BYTES = 5_000_000  # Maximum download size in bytes for a feed or web page.
MAX_IMAGES = 4                  # Maximum number of images sent from one article.
IMAGE_KEEP_SECONDS = 2 * 86400  # Number of seconds downloaded images are kept.
ALERT_WORDS = 5                 # Number of leading words used as the title when an article has no title.
# Command menu in the SimpleX app: 'label':/'command <parameter>'
BOT_COMMANDS = ("'Help':/help,'Subscribe':/'sub <link> <name>','Unsubscribe':/'unsub <ID>',"
                "'My feeds':/list,'Rename':/'rename <ID> <name>',"
                "'Whitelist':/'whitelist [ID] <keywords>',"
                "'Blacklist':/'blacklist [ID] <keywords>',"
                "'Feeder options':/'feeder <ID> <ogimages|altid> <on|off>',"
                "'Import OPML':/import,'Export OPML':/export,'Clear all':/clearall,'New chat':/new")
# ------------------------------------------

HELP = """*gossipbot*

/sub <link> [name] [rss|website|alert] - Subscribe
/sub <ID> [rss|website|alert] - Change an existing feed mode
/unsub <ID>|ALL - Unsubscribe
/list - Subscriptions
/rename <ID> <name> - Change the shown name
/whitelist [ID] "keywords" - Send only matching articles
/blacklist [ID] "keywords" - Skip matching articles
  Without ID: apply globally to every feed
  With ID: apply only to that feed
  Use remove instead of keywords to clear the list
/feeder <ID> ogimages|altid on|off - Feeder options
/import - How to import an OPML file
/export - Save your feeds as OPML
/clearall - Delete all data for this chat
/new - One-time link for a new, separate chat

*Where the text comes from* (set with /sub):
No word or rss: From the RSS feed
website: From the website
alert: No text, only title, name, date and link
website and alert cannot be used together!
To change it, send /sub again with the same link and rss, website or alert.

*Feeder options*:
ogimages: If the feed has no picture, use the preview picture of the website
altid: Recognise articles by link and title (for feeds that repeat their IDs)"""

IMPORT_HELP = "Send me an .opml file as an attachment to import your feeds."


# ---------------- Downloading and parsing ----------------

def check_url(url):
    """Allows only public http(s) addresses, so users cannot reach the phone or LAN."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Only http or https links are allowed.")
    for info in socket.getaddrinfo(parts.hostname, None):
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise ValueError("Local network addresses are not allowed.")


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url):
    check_url(url)
    opener = urllib.request.build_opener(SafeRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 gossipbot"})
    with opener.open(request, timeout=20) as response:
        data = response.read(MAX_DOWNLOAD_BYTES)
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


def parse_xml(data):
    if b"<!ENTITY" in data:
        raise ValueError("XML with entity definitions is not accepted.")
    return ET.fromstring(data.strip())


class TextExtractor(HTMLParser):
    """HTML to plain text. With article=True it keeps only paragraph-like content."""
    BLOCKS = ("p", "li", "h2", "h3", "blockquote", "pre")
    SKIP = ("script", "style", "nav", "header", "footer", "aside", "form")

    def __init__(self, article=False, base_url=""):
        super().__init__()
        self.base_url = base_url
        self.link = None  # (url, index of the first text part)
        self.images = []
        self.article = article
        self.parts = []
        self.skip = 0
        self.inside = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in self.SKIP and self.article:
            self.skip += 1
        if tag == "a" and attrs.get("href"):
            self.link = (urljoin(self.base_url, attrs["href"]), len(self.parts))
        if tag in self.BLOCKS:
            self.inside += 1
        if tag in self.BLOCKS or tag == "br":
            self.parts.append("\n")
        source = attrs.get("data-src") or attrs.get("src")
        if tag == "img" and source and not self.skip:
            self.images.append(urljoin(self.base_url, source))

    def handle_endtag(self, tag):
        if tag == "a" and self.link:
            url, start = self.link
            self.link = None
            label = "".join(self.parts[start:])
            if label.strip() and url.startswith("http"):
                self.parts[start:] = [format_link(label, url)]
        if tag in self.SKIP and self.article:
            self.skip = max(0, self.skip - 1)
        if tag in self.BLOCKS:
            self.inside = max(0, self.inside - 1)
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip and (self.inside or not self.article):
            self.parts.append(data)


def format_link(label, url):
    """Returns a SimpleX hyperlink: [text](url)."""
    text = " ".join(label.split())
    url = url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
    if text == url:
        return url
    # SimpleX rejects link texts containing punctuation or brackets
    if any(c not in "-_" and unicodedata.category(c).startswith("P") for c in text):
        return f"{label} ({url})"
    edge = " " if label[-1:].isspace() else ""
    lead = " " if label[:1].isspace() else ""
    return f"{lead}[{text}]({url}){edge}"


def format_url(label, url):
    """Returns a compact, consistently formatted SimpleX link."""
    if not url:
        return "-"
    return format_link(label, url)


def html_to_text(html, article=False, base_url=""):
    parser = TextExtractor(article, base_url)
    parser.feed(html)
    parser.close()
    lines = [line.strip() for line in "".join(parser.parts).splitlines()]
    return "\n\n".join(line for line in lines if line)


def full_article(link):
    """Returns (text, picture_links) of the article on the website."""
    html = download(link).decode("utf-8", errors="replace")
    start, end = html.find("<article"), html.rfind("</article>")
    if start >= 0 and end > start:
        html = html[start:end]
    parser = TextExtractor(True, link)
    parser.feed(html)
    parser.close()
    lines = [line.strip() for line in "".join(parser.parts).splitlines()]
    images = [url for url in dict.fromkeys(parser.images) if url.startswith("http")]
    return "\n\n".join(line for line in lines if line), images[:MAX_IMAGES]


def feed_images(item):
    """Picture links found in the feed item itself."""
    parser = TextExtractor(False, item["link"])
    parser.feed(item["body"])
    parser.close()
    unique = dict.fromkeys(parser.images + item["media"])
    return [url for url in unique if url.startswith("http")][:MAX_IMAGES]


def prepare_image(url):
    """Downloads a picture. Returns (file_path, preview) or None if it cannot be used."""
    if Image is None:
        return None
    try:
        picture = Image.open(io.BytesIO(download(url)))
        if min(picture.size) < 64:  # tracking pixels and icons
            return None
        picture = picture.convert("RGB")
        folder = os.path.join(DATA_DIR, "img")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{time.time_ns()}.jpg")
        picture.thumbnail((1024, 1024))
        picture.save(path, "JPEG", quality=70)
        small = picture.copy()
        for size, quality in ((256, 60), (192, 45), (128, 35)):
            small.thumbnail((size, size))
            buffer = io.BytesIO()
            small.save(buffer, "JPEG", quality=quality)
            if len(buffer.getvalue()) < 9000:
                break
        return path, "data:image/jpg;base64," + base64.b64encode(buffer.getvalue()).decode()
    except Exception as error:  # Pillow raises many different error types
        print(f"Image failed ({url}): {error}")
        return None


def remove_old_images():
    folder = os.path.join(DATA_DIR, "img")
    if not os.path.isdir(folder):
        return
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if name.endswith(".jpg") and time.time() - os.path.getmtime(path) > IMAGE_KEEP_SECONDS:
            os.remove(path)


def local(element):
    return element.tag.rsplit("}", 1)[-1]


def parse_date(text):
    for reader in (parsedate_to_datetime, lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))):
        try:
            value = reader(text)
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError, IndexError):
            pass
    return None


def parse_feed(data, base_url):
    """Reads RSS, RDF and Atom. Returns (feed_title, items sorted oldest first)."""
    root = parse_xml(data)
    if local(root) not in ("rss", "RDF", "feed"):
        raise ValueError("This link is not an RSS or Atom feed.")
    head = root if local(root) == "feed" else next((e for e in root if local(e) == "channel"), root)
    feed_title = next((e.text for e in head if local(e) == "title" and e.text), base_url)
    items = []
    for node in root.iter():
        if local(node) not in ("item", "entry"):
            continue
        fields, link, media, tags = {}, "", [], []
        for child in node.iter():
            name = local(child)
            kind = child.get("type", "") + child.get("medium", "")
            if name == "category":
                tags.append(child.get("term") or (child.text or "").strip())
            if name == "thumbnail" or (name in ("enclosure", "content") and "image" in kind):
                if child.get("url"):
                    media.append(urljoin(base_url, child.get("url")))
            if name == "link":
                if child.get("rel", "alternate") == "alternate":
                    link = link or child.get("href") or (child.text or "").strip()
            elif child.text and child.text.strip():
                fields.setdefault(name, child.text.strip())
        link = urljoin(base_url, link) if link else ""
        guid = fields.get("guid") or fields.get("id") or link or fields.get("title")
        if not guid:
            continue
        body = fields.get("encoded") or fields.get("description") or fields.get("content") or fields.get("summary", "")
        date = parse_date(fields.get("pubDate") or fields.get("published") or fields.get("updated") or fields.get("date", ""))
        items.append({"guid": guid, "title": fields.get("title", ""), "link": link, "body": body,
                      "date": date, "media": media, "tags": [tag for tag in tags if tag]})
    items.reverse()
    items.sort(key=lambda i: i["date"] or datetime.min.replace(tzinfo=timezone.utc))
    return feed_title.strip(), items


def split_text(text):
    parts = []
    while len(text) > MAX_MESSAGE_CHARS:
        cut = text.rfind("\n", MAX_MESSAGE_CHARS // 2, MAX_MESSAGE_CHARS)
        if cut < 0:
            cut = text.rfind(" ", MAX_MESSAGE_CHARS // 2, MAX_MESSAGE_CHARS)
        if cut < 0:
            cut = MAX_MESSAGE_CHARS
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    parts.append(text)
    return parts


# ---------------- Database ----------------

def open_database():
    if DRY_RUN:
        db = sqlite3.connect(":memory:")
    else:
        os.makedirs(DATA_DIR, exist_ok=True)
        path = os.path.join(DATA_DIR, "bot.db")
        if os.path.exists(path):
            print(f"Warning: the existing database will be updated: {path}")
        db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS folders(id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat INTEGER, name TEXT, UNIQUE(chat, name));
        CREATE TABLE IF NOT EXISTS feeds(id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat INTEGER, url TEXT, title TEXT, folder INTEGER, full INTEGER DEFAULT 0,
            fresh INTEGER DEFAULT 1, next_check REAL DEFAULT 0, error TEXT, UNIQUE(chat, url));
        CREATE TABLE IF NOT EXISTS article_keys(feed INTEGER, identifier TEXT,
            stored_at REAL DEFAULT (strftime('%s', 'now')), UNIQUE(feed, identifier));
        CREATE TABLE IF NOT EXISTS article_versions(feed INTEGER, identity TEXT,
            fingerprint TEXT, UNIQUE(feed, identity));
        CREATE TABLE IF NOT EXISTS pending_articles(feed INTEGER, guid TEXT, item TEXT,
            queued_at REAL DEFAULT 0, PRIMARY KEY(feed, guid));
        CREATE TABLE IF NOT EXISTS pending_drops(feed INTEGER PRIMARY KEY, count INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS bot_settings(chat INTEGER, key TEXT, value TEXT,
            PRIMARY KEY(chat, key));
    """)
    if "mode" not in [row["name"] for row in db.execute("PRAGMA table_info(feeds)")]:
        db.execute("ALTER TABLE feeds ADD COLUMN mode TEXT DEFAULT ''")
        db.execute("UPDATE feeds SET mode='full' WHERE full=1")
        db.commit()
    if "opml" not in [row["name"] for row in db.execute("PRAGMA table_info(feeds)")]:
        db.execute("ALTER TABLE feeds ADD COLUMN opml TEXT DEFAULT ''")
        db.commit()
    tables = {row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "seen" in tables and "article_keys" not in tables:
        db.execute("ALTER TABLE seen RENAME TO article_keys")
        db.execute("ALTER TABLE article_keys RENAME COLUMN guid TO identifier")
        db.execute("ALTER TABLE article_keys RENAME COLUMN seen_at TO stored_at")
        db.commit()
    elif "article_keys" in tables:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(article_keys)")}
        if "guid" in columns:
            db.execute("ALTER TABLE article_keys RENAME COLUMN guid TO identifier")
        if "seen_at" in columns:
            db.execute("ALTER TABLE article_keys RENAME COLUMN seen_at TO stored_at")
        db.commit()
    if "stored_at" not in [row["name"] for row in db.execute("PRAGMA table_info(article_keys)")]:
        db.execute("ALTER TABLE article_keys ADD COLUMN stored_at REAL DEFAULT 0")
        db.execute("UPDATE article_keys SET stored_at=strftime('%s', 'now') WHERE stored_at=0")
        db.commit()
    prune_article_keys(db)
    return db


def prune_article_keys(db, feed_id=None):
    """Keeps recent duplicate-detection keys, with a configurable per-feed cap."""
    feeds = [feed_id] if feed_id is not None else [
        row["id"] for row in db.execute("SELECT id FROM feeds")
    ]
    cutoff = time.time() - ARTICLE_KEY_RETENTION_DAYS * 86400
    for current_feed in feeds:
        if ARTICLE_KEY_RETENTION_DAYS:
            db.execute(
                "DELETE FROM article_keys WHERE feed=? AND stored_at<?",
                (current_feed, cutoff),
            )
        if MAX_ARTICLE_KEYS_PER_FEED:
            db.execute(
                "DELETE FROM article_keys WHERE feed=? AND rowid NOT IN "
                "(SELECT rowid FROM article_keys WHERE feed=? ORDER BY rowid DESC LIMIT ?)",
                (current_feed, current_feed, MAX_ARTICLE_KEYS_PER_FEED),
            )


def prune_pending_articles(db, feed_id):
    """Drops oldest queued articles only when the pending limit is enabled."""
    if not MAX_PENDING_PER_FEED:
        return
    excess = db.execute(
        "SELECT COUNT(*) FROM pending_articles WHERE feed=?", (feed_id,)
    ).fetchone()[0] - MAX_PENDING_PER_FEED
    if excess <= 0:
        return
    old_rows = db.execute(
        "SELECT rowid FROM pending_articles WHERE feed=? ORDER BY rowid LIMIT ?",
        (feed_id, excess),
    ).fetchall()
    db.executemany(
        "DELETE FROM pending_articles WHERE rowid=?",
        [(row["rowid"],) for row in old_rows],
    )
    db.execute(
        "INSERT INTO pending_drops(feed, count) VALUES(?, ?) "
        "ON CONFLICT(feed) DO UPDATE SET count=count+?",
        (feed_id, excess, excess),
    )


def queue_article(db, feed, item):
    """Queues an article before sending, so failures can be retried after restart."""
    if item_is_remembered(db, feed["id"], item):
        return False
    key = item_keys(feed, item)[0]
    stored_item = dict(item)
    if stored_item.get("date") is not None:
        stored_item["date"] = stored_item["date"].isoformat()
    db.execute(
        "INSERT OR IGNORE INTO pending_articles(feed, guid, item, queued_at) "
        "VALUES(?, ?, ?, ?)",
        (feed["id"], key, json.dumps(stored_item), time.time()),
    )
    prune_pending_articles(db, feed["id"])
    db.commit()
    return True


def send_pending_article(sx, db, ready_chats=None):
    """Sends at most one queued article. Pending rows remain if sending fails."""
    pending = db.execute("""
        SELECT p.rowid AS pending_rowid, p.feed, p.guid, p.item
        FROM pending_articles AS p
        JOIN feeds AS f ON f.id=p.feed
        ORDER BY p.rowid LIMIT 1
    """).fetchone()
    if not pending:
        return False
    feed = db.execute("SELECT * FROM feeds WHERE id=?", (pending["feed"],)).fetchone()
    if ready_chats is not None and feed["chat"] not in ready_chats:
        raise RuntimeError(
            f"Chat {feed['chat']} is not ready for SMP delivery; article remains pending."
        )
    item = json.loads(pending["item"])
    if item.get("date"):
        item["date"] = datetime.fromisoformat(item["date"])
    drop_row = db.execute(
        "SELECT count FROM pending_drops WHERE feed=?", (pending["feed"],)
    ).fetchone()
    if drop_row:
        sx.send(
            feed["chat"],
            f"{drop_row['count']} older article(s) were skipped because "
            f"MAX_PENDING_PER_FEED={MAX_PENDING_PER_FEED} was reached. "
            "Increase this limit to avoid missing articles during an outage.",
        )
        db.execute("DELETE FROM pending_drops WHERE feed=?", (pending["feed"],))
        db.commit()
    send_article(sx, db, feed, item)
    db.execute("DELETE FROM pending_articles WHERE rowid=?", (pending["pending_rowid"],))
    remember_item(db, pending["feed"], item)
    prune_article_keys(db, pending["feed"])
    db.commit()
    return True


def add_feed(db, chat, url, title=None, mode=""):
    if db.execute("SELECT 1 FROM feeds WHERE chat=? AND url=?", (chat, url)).fetchone():
        return None
    if db.execute("SELECT COUNT(*) FROM feeds WHERE chat=?", (chat,)).fetchone()[0] >= MAX_FEEDS_PER_CHAT:
        raise ValueError(f"You reached the limit ({MAX_FEEDS_PER_CHAT} feeds).")
    cursor = db.execute("INSERT INTO feeds(chat, url, title, mode) VALUES(?,?,?,?)",
                        (chat, url, title or url, mode))
    return cursor.lastrowid


FEEDER_OPTIONS = {"ogimages": "fetchOgImages", "altid": "alternateId"}
KEYWORD_ATTRS = ("WhitelistKeywords", "BlacklistKeywords")


def settings(feed):
    """Feeder settings and folder name of a feed, as stored from OPML."""
    data = json.loads(feed["opml"] or "{}")
    data.setdefault("attrs", {})
    data.setdefault("folder", "")
    return data


def keyword_list(value):
    """Returns normalized comma-separated keywords."""
    words = []
    for word in (value or "").split(","):
        normalized = word.strip().casefold()
        if normalized and normalized not in words:
            words.append(normalized)
    return words


def normalize_keywords(value):
    """Returns a display-friendly, deduplicated comma-separated keyword list."""
    return ", ".join(keyword_list(value))


def global_keyword_settings(db, chat):
    rows = db.execute(
        "SELECT key, value FROM bot_settings WHERE chat=? "
        "AND key IN ('WhitelistSetting', 'BlacklistSetting')", (chat,)
    ).fetchall()
    return {row["key"]: row["value"] for row in rows}


def set_global_keyword_setting(db, chat, key, value):
    db.execute(
        "INSERT INTO bot_settings(chat, key, value) VALUES(?,?,?) "
        "ON CONFLICT(chat, key) DO UPDATE SET value=excluded.value",
        (chat, key, normalize_keywords(value)),
    )


def item_matches_keywords(feed, item, global_settings=None):
    """Returns whether an item passes the feed's blacklist and whitelist."""
    attrs = settings(feed)["attrs"]
    whitelist_groups = [
        keyword_list(value) for value in (
            global_settings.get("WhitelistSetting", "") if global_settings else "",
            attrs.get("WhitelistKeywords"),
        ) if value
    ]
    blacklist = keyword_list(attrs.get("BlacklistKeywords") or attrs.get("BlackistKeywords"))
    blacklist += keyword_list(global_settings.get("BlacklistSetting", "") if global_settings else "")
    tags = " ".join(item.get("tags", []))
    text = f"{item.get('title', '')}\n{tags}\n{html_to_text(item.get('body', ''), base_url=item.get('link', ''))}".casefold()
    if any(keyword in text for keyword in blacklist):
        return False
    return all(any(keyword in text for keyword in whitelist) for whitelist in whitelist_groups)


def canonical_url(url):
    """Returns a stable URL key, removing fragments and common tracking fields."""
    if not url:
        return ""
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    if parts.port:
        host = f"{host}:{parts.port}"
    if parts.username or parts.password:
        return ""
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.casefold().startswith(("utm_", "fbclid"))
    ]
    query.sort()
    path = parts.path or "/"
    return parts._replace(
        scheme=parts.scheme.lower(),
        netloc=host,
        path=path,
        params="",
        query=urlencode(query),
        fragment="",
    ).geturl()


def item_keys(feed, item):
    """Ids under which an item is remembered. Feeder's alternateId uses link and title."""
    if settings(feed)["attrs"].get("alternateId") == "true":
        return [item["link"] + "\n" + item["title"]]
    link = canonical_url(item.get("link", ""))
    title = " ".join(item.get("title", "").split()).casefold()
    content_hash = hashlib.sha256(f"{title}\n{link}".encode("utf-8")).hexdigest()
    keys = [item["guid"]]
    if link:
        keys.append(f"url:{link}")
    keys.append(f"hash:{content_hash}")
    return keys


def item_is_remembered(db, feed_id, item):
    """Checks stored duplicate-detection keys and pending rows."""
    feed = db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
    keys = set(item_keys(feed, item))
    if db.execute(
        "SELECT 1 FROM article_keys WHERE feed=? AND identifier IN ({}) LIMIT 1".format(
            ",".join("?" * len(keys))
        ),
        (feed_id, *keys),
    ).fetchone():
        return True
    for row in db.execute(
        "SELECT item FROM pending_articles WHERE feed=?", (feed_id,)
    ).fetchall():
        pending = json.loads(row["item"])
        if pending.get("date"):
            pending["date"] = datetime.fromisoformat(pending["date"])
        if keys.intersection(item_keys(feed, pending)):
            return True
    return False


def item_fingerprint(item):
    """Builds a content fingerprint used to recognise changed articles."""
    title = " ".join(item.get("title", "").split()).casefold()
    link = canonical_url(item.get("link", ""))
    body = " ".join(html_to_text(item.get("body", ""), base_url=item.get("link", "")).split())
    date = item.get("date")
    date_text = date.isoformat() if date else ""
    return hashlib.sha256(
        f"{title}\n{link}\n{date_text}\n{body}".encode("utf-8")
    ).hexdigest()


def item_identity(item):
    """Uses the canonical URL as the version identity, falling back to GUID."""
    return f"url:{canonical_url(item.get('link', ''))}" if item.get("link") else item.get("guid", "")


def item_is_updated(db, feed_id, item):
    """Returns True only when a previously seen article has changed."""
    row = db.execute(
        "SELECT fingerprint FROM article_versions WHERE feed=? AND identity=?",
        (feed_id, item_identity(item)),
    ).fetchone()
    return bool(row and row["fingerprint"] != item_fingerprint(item))


def remember_item(db, feed_id, item):
    """Stores every stable identifier for an item."""
    feed = db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
    db.executemany(
        "INSERT OR IGNORE INTO article_keys(feed, identifier) VALUES(?, ?)",
        [(feed_id, key) for key in item_keys(feed, item)],
    )
    db.execute(
        "INSERT INTO article_versions(feed, identity, fingerprint) VALUES(?, ?, ?) "
        "ON CONFLICT(feed, identity) DO UPDATE SET fingerprint=excluded.fingerprint",
        (feed_id, item_identity(item), item_fingerprint(item)),
    )


def og_image(link):
    """Returns the preview picture of a web page, or None."""
    class Meta(HTMLParser):
        image = None

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "meta" and attrs.get("property") == "og:image" and attrs.get("content"):
                self.image = self.image or urljoin(link, attrs["content"])

    parser = Meta()
    parser.feed(download(link).decode("utf-8", errors="replace"))
    return parser.image


# ---------------- OPML ----------------

def import_opml(db, chat, data):
    if isinstance(data, bytes):
        data = data.decode("utf-8", errors="replace")
    data = re.sub(
        r'<GossipBot:(Whitelist|Blacklist)Setting\s*=\s*("[^"]*"|\'[^\']*\')\s*/>',
        lambda match: f'<GossipBot:{match.group(1)}Setting value={match.group(2)} />',
        data,
        flags=re.I,
    )
    if "GossipBot:" in data and "xmlns:GossipBot=" not in data:
        data = re.sub(
            r"<opml\b",
            '<opml xmlns:GossipBot="urn:gossipbot"',
            data,
            count=1,
            flags=re.I,
        )
    root = parse_xml(data.encode("utf-8"))
    body = root.find("body")
    if body is None:
        raise ValueError("This is not an OPML file.")
    imported_settings = []
    for node in root.iter():
        name = local(node)
        if name in ("WhitelistSetting", "BlacklistSetting"):
            value = node.get("value", node.get("keywords", node.text or ""))
            set_global_keyword_setting(db, chat, name, value)
            imported_settings.append(name)
    added = updated = skipped = 0
    conflicts = []

    def walk(node, path):
        nonlocal added, updated, skipped
        for outline in node.findall("outline"):
            url = (outline.get("xmlUrl") or "").strip()
            name = outline.get("title") or outline.get("text") or ""
            if not url:
                walk(outline, path + [name])
                continue
            attrs = {}
            for key, value in outline.attrib.items():
                local_name = key.split("}", 1)[1] if "}" in key else key.split(":", 1)[-1]
                attrs[local_name] = normalize_keywords(value) if local_name in KEYWORD_ATTRS + ("BlackistKeywords",) else value
            stored = json.dumps({"attrs": attrs, "folder": " / ".join(path)})
            full = attrs.get("fullTextByDefault") == "true"
            mode = outline.get("gossipMode") or ("full" if full else "")
            conflict = mode == "alert" and full
            if conflict:
                mode = "choose"  # paused until the user picks one
            old = db.execute("SELECT * FROM feeds WHERE chat=? AND url=?", (chat, url)).fetchone()
            try:
                if old:
                    # keep "alert", which a plain Feeder file does not know about
                    if old["mode"] == "alert" and outline.get("gossipMode") is None:
                        mode = "alert"
                    changed = settings(old)["attrs"].get("alternateId") != attrs.get("alternateId")
                    db.execute("UPDATE feeds SET title=?, mode=?, opml=?, fresh=? WHERE id=?",
                               (name or old["title"], mode, stored,
                                2 if changed and not old["fresh"] else old["fresh"], old["id"]))
                    updated += 1
                else:
                    new_id = add_feed(db, chat, url, name, mode)
                    db.execute("UPDATE feeds SET opml=? WHERE id=?", (stored, new_id))
                    added += 1
                if conflict:
                    conflicts.append((name or url, url))
            except ValueError:
                skipped += 1

    walk(body, [])
    answer = (f"Import done: {added} new, {updated} updated, {skipped} skipped. "
              "Articles will arrive gradually.")
    if imported_settings:
        answer += "\nGlobal keyword settings imported: " + ", ".join(imported_settings) + "."
    if conflicts:
        answer += "\n\nBoth website and alert are set for these feeds. They are paused; choose one:"
        for name, url in conflicts:
            answer += f"\n\n{name}\n/'sub {url} website'\n/'sub {url} alert'"
    return answer


def export_opml(db, chat):
    folders = {}
    for feed in db.execute("SELECT * FROM feeds WHERE chat=? ORDER BY id", (chat,)):
        try:
            data = settings(feed)
            attrs = dict(data["attrs"])
            attrs["fullTextByDefault"] = "true" if feed["mode"] in ("full", "choose") else "false"
            for key in KEYWORD_ATTRS + ("BlackistKeywords",):
                if attrs.get(key):
                    attrs[key] = normalize_keywords(attrs[key])
            line = "<outline " + " ".join(
                f"{'GossipBot' if key in KEYWORD_ATTRS or key == 'BlackistKeywords' else 'feeder'}:"
                f"{key}={quoteattr(value)}" for key, value in attrs.items()
            )
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            raise ValueError(f"Invalid saved settings for feed {feed['id']}: {error}") from error
        line += (f' gossipMode={quoteattr("alert" if feed["mode"] == "choose" else feed["mode"])} type="rss" title={quoteattr(feed["title"])} '
                 f'text={quoteattr(feed["title"])} xmlUrl={quoteattr(feed["url"])}/>')
        folders.setdefault(data["folder"], []).append(line)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<opml version="1.1" xmlns:feeder="urn:gossipbot:feeder" '
           'xmlns:GossipBot="urn:gossipbot">', "<body>"]
    global_settings = global_keyword_settings(db, chat)
    for key in ("WhitelistSetting", "BlacklistSetting"):
        value = global_settings.get(key, "")
        out.append(f'<GossipBot:{key} value={quoteattr(value)} />')
    for folder, lines in folders.items():
        if folder:
            out.append(f"<outline title={quoteattr(folder)} text={quoteattr(folder)}>")
        out += lines
        if folder:
            out.append("</outline>")
    out += ["</body>", "</opml>"]
    os.makedirs(os.path.join(DATA_DIR, "out"), exist_ok=True)
    path = os.path.join(DATA_DIR, "out", f"feeds_{chat}_{time.time_ns()}.opml")
    with open(path, "x", encoding="utf-8") as file:
        file.write("\n".join(out))
    return path


# ---------------- SimpleX ----------------

class SimpleX:
    """Minimal client for the SimpleX CLI WebSocket API."""

    def __init__(self):
        self.ws = websocket.create_connection(WS_URL, timeout=30)
        self.counter = 0
        self.events = deque()

    def receive(self, timeout):
        self.ws.settimeout(timeout)
        data = json.loads(self.ws.recv())
        resp = data.get("resp", {})
        return data.get("corrId"), resp.get("Right") or resp.get("Left") or resp

    def command(self, cmd):
        self.counter += 1
        corr_id = str(self.counter)
        self.ws.send(json.dumps({"corrId": corr_id, "cmd": cmd}))
        deadline = time.time() + 60
        while time.time() < deadline:
            got_id, resp = self.receive(60)
            if got_id != corr_id:
                self.events.append(resp)  # keep events for later
                continue
            if "error" in str(resp.get("type", "")).lower():
                raise RuntimeError(f"SimpleX error for '{cmd[:30]}': {json.dumps(resp)[:300]}")
            return resp
        raise RuntimeError("SimpleX did not answer in time")

    def next_event(self):
        if self.events:
            return self.events.popleft()
        try:
            return self.receive(1)[1]
        except websocket.WebSocketTimeoutException:
            return None

    def user_id(self):
        return self.command("/user")["user"]["userId"]

    def ready_chats(self):
        chats = set()
        for contact in self.command(f"/_contacts {self.user_id()}").get("contacts", []):
            status = (contact.get("activeConn") or {}).get("connStatus")
            if isinstance(status, dict):
                status = status.get("type")
            if status in ("ready", "sndReady", "snd-ready") and contact.get("contactStatus", "active") == "active":
                chats.add(contact["contactId"])
        return chats

    def send(self, chat, text="", file_path=None, quoted=None, preview=None):
        """Sends one message and returns its item id (used for replies)."""
        if DRY_RUN:
            print(f"[DRY_RUN] to chat {chat}: {file_path or text[:200]!r}")
            return None
        message = {"msgContent": {"type": "file" if file_path else "text", "text": text}, "mentions": {}}
        if preview:
            message["msgContent"] = {"type": "image", "text": text, "image": preview}
        if file_path:
            message["fileSource"] = {"filePath": file_path}
        if quoted:
            message["quotedItemId"] = quoted
        response = self.command(f"/_send @{chat} json {json.dumps([message])}")
        time.sleep(0.5)
        try:
            return response["chatItems"][0]["chatItem"]["meta"]["itemId"]
        except (KeyError, IndexError, TypeError):
            # SimpleX can accept the send without returning a local item ID.
            # Read receipts ("seen") are a separate, later status and are not
            # required to confirm that the send command was accepted.
            return None

    def reply(self, chat, text):
        for part in split_text(text):
            self.send(chat, part)


def find_link(data):
    """Searches a response for a SimpleX link."""
    if isinstance(data, dict):
        for key in ("connShortLink", "connFullLink"):
            if data.get(key):
                return data[key]
        data = list(data.values())
    if isinstance(data, list):
        for value in data:
            link = find_link(value)
            if link:
                return link
    return None


# ---------------- Commands ----------------

def number(text):
    return int(text.strip().lstrip("#Mm"))


def own_feed(db, chat, text):
    row = db.execute("SELECT * FROM feeds WHERE chat=? AND id=?", (chat, number(text))).fetchone()
    if not row:
        raise ValueError("You have no feed with this ID. See /list")
    return row


def list_feeds(db, chat):
    rows = db.execute("SELECT * FROM feeds WHERE chat=? ORDER BY id", (chat,)).fetchall()
    global_settings = global_keyword_settings(db, chat)
    lines = [] if rows else ["You have no subscriptions yet."]
    for row in rows:
        shown = "website" if row["mode"] == "full" else row["mode"]
        mode = f" [{shown}]" if shown else ""
        attrs = settings(row)["attrs"]
        if attrs.get("WhitelistKeywords"):
            mode += f" [whitelist: {normalize_keywords(attrs['WhitelistKeywords'])}]"
        if attrs.get("BlacklistKeywords") or attrs.get("BlackistKeywords"):
            mode += f" [blacklist: {normalize_keywords(attrs.get('BlacklistKeywords') or attrs.get('BlackistKeywords'))}]"
        error = " Error: " + row["error"] if row["error"] else ""
        lines.append(f"{row['id']} – {row['title']}{mode}{error}")
    if global_settings.get("WhitelistSetting"):
        lines.append(f"Global whitelist: {normalize_keywords(global_settings['WhitelistSetting'])}")
    if global_settings.get("BlacklistSetting"):
        lines.append(f"Global blacklist: {normalize_keywords(global_settings['BlacklistSetting'])}")
    return "\n".join(lines)


def read_mode(word):
    """Returns the stored mode name, or None if the word is not a mode."""
    return {"website": "full", "full": "full", "alert": "alert", "alertonly": "alert",
            "rss": "", "normal": ""}.get(word.lower())


def set_feed_keywords(feed, attr, value):
    data = settings(feed)
    data["attrs"][attr] = normalize_keywords(value)
    return json.dumps(data)


def handle_command(sx, db, chat, text):
    words = text.split()
    command, args = words[0].lower(), words[1:]
    if command == "/sub" and args:
        if args[0].isdigit():
            feed = own_feed(db, chat, args[0])
            if len(args) > 2:
                raise ValueError("Use /sub <ID> [rss|website|alert].")
            mode = read_mode(args[1]) if len(args) == 2 else ""
            if len(args) == 2 and mode is None:
                raise ValueError("Use /sub <ID> [rss|website|alert].")
            db.execute("UPDATE feeds SET mode=? WHERE id=?", (mode, feed["id"]))
            mode_name = "RSS" if not mode else "website" if mode == "full" else "alert"
            answer = f"Feed mode updated to {mode_name} for {feed['title']}."
            db.commit()
            sx.reply(chat, answer)
            return
        url, rest, mode = args[0], args[1:], None
        if {"full", "alert"} <= {read_mode(word) for word in rest[-2:]}:
            sx.reply(chat, "Website and alert cannot be used together. Send /sub again with only one of them.")
            return
        if rest and read_mode(rest[-1]) is not None:
            mode = read_mode(rest.pop())
        name = " ".join(rest)
        check_url(url)
        feed_title, _ = parse_feed(download(url), url)  # fails early if it is not a feed
        old = db.execute("SELECT * FROM feeds WHERE chat=? AND url=?", (chat, url)).fetchone()
        if old:
            db.execute("UPDATE feeds SET title=?, mode=? WHERE id=?",
                       (name or old["title"], old["mode"] if mode is None else mode, old["id"]))
            answer = f"Updated, ID: {old['id']}"
        else:
            new_id = add_feed(db, chat, url, name or feed_title, mode or "")
            answer = f"Subscribed: {name or feed_title} (ID: {new_id})"
    elif command == "/unsub" and len(args) == 1:
        if args[0].lower() == "all":
            db.execute("DELETE FROM article_keys WHERE feed IN (SELECT id FROM feeds WHERE chat=?)", (chat,))
            db.execute("DELETE FROM pending_articles WHERE feed IN "
                       "(SELECT id FROM feeds WHERE chat=?)", (chat,))
            db.execute("DELETE FROM feeds WHERE chat=?", (chat,))
            answer = ("Unsubscribed all feeds. Your feed list is empty. "
                      "Global white/blacklist keywords not deleted (only feed-specific ones). "
                      "You can delete these white/blacklist with /clearall.")
        else:
            feed = own_feed(db, chat, args[0])
            db.execute("DELETE FROM article_keys WHERE feed=?", (feed["id"],))
            db.execute("DELETE FROM pending_articles WHERE feed=?", (feed["id"],))
            db.execute("DELETE FROM feeds WHERE id=?", (feed["id"],))
            answer = f"Unsubscribed: {feed['title']}"
    elif command == "/clearall":
        db.execute("DELETE FROM article_keys WHERE feed IN (SELECT id FROM feeds WHERE chat=?)", (chat,))
        db.execute("DELETE FROM pending_articles WHERE feed IN "
                   "(SELECT id FROM feeds WHERE chat=?)", (chat,))
        db.execute("DELETE FROM feeds WHERE chat=?", (chat,))
        db.execute("DELETE FROM folders WHERE chat=?", (chat,))
        db.execute("DELETE FROM bot_settings WHERE chat=?", (chat,))
        answer = ("Cleared all data for this chat. Feed list, subscriptions, folders, "
                  "and global white/blacklist keywords were deleted.")
    elif command == "/import":
        answer = IMPORT_HELP
    elif command == "/list":
        answer = list_feeds(db, chat)
    elif command == "/rename" and len(args) > 1:
        feed = own_feed(db, chat, args[0])
        db.execute("UPDATE feeds SET title=? WHERE id=?", (" ".join(args[1:]), feed["id"]))
        answer = "Renamed."
    elif command in ("/whitelist", "/blacklist") and not args:
        raise ValueError(f"Use {command} [ID] \"keywords\" or {command} [ID] remove.")
    elif command in ("/whitelist", "/blacklist") and args:
        attr = "WhitelistKeywords" if command == "/whitelist" else "BlacklistKeywords"
        key = "WhitelistSetting" if command == "/whitelist" else "BlacklistSetting"
        if args[0].isdigit():
            feed = own_feed(db, chat, args[0])
            value = " ".join(args[1:]).strip().strip("\"'")
            if value.lower() == "remove":
                value = ""
            db.execute("UPDATE feeds SET opml=? WHERE id=?", (set_feed_keywords(feed, attr, value), feed["id"]))
            answer = (f"{command[1:].title()} removed from {feed['title']}."
                      if not value else f"{command[1:].title()} updated for {feed['title']}.")
        else:
            value = " ".join(args).strip().strip("\"'")
            if value.lower() == "remove":
                value = ""
            set_global_keyword_setting(db, chat, key, value)
            answer = (f"{command[1:].title()} removed globally."
                      if not value else f"{command[1:].title()} updated globally.")
    elif (command == "/feeder" and len(args) == 3 and args[1].lower() in FEEDER_OPTIONS
          and args[2].lower() in ("on", "off")):
        feed = own_feed(db, chat, args[0])
        data = settings(feed)
        data["attrs"][FEEDER_OPTIONS[args[1].lower()]] = "true" if args[2].lower() == "on" else "false"
        # fresh=2: remember the current items again without sending them
        fresh = 2 if args[1].lower() == "altid" and not feed["fresh"] else feed["fresh"]
        db.execute("UPDATE feeds SET opml=?, fresh=? WHERE id=?", (json.dumps(data), fresh, feed["id"]))
        answer = f"{args[1]} is {args[2]} for {feed['title']}"
    elif command == "/export":
        if DRY_RUN:
            answer = "Export is skipped in DRY_RUN mode."
        else:
            sx.send(chat, "OPML export", file_path=export_opml(db, chat))
            return
    elif command == "/new":
        if DRY_RUN:
            answer = "Invitation links are skipped in DRY_RUN mode."
        else:
            link = find_link(sx.command(f"/_connect {sx.user_id()}"))
            answer = f"One-time link for a new chat:\n{link}"
    else:
        answer = HELP
    db.commit()
    sx.reply(chat, answer)


def handle_event(sx, db, event, pending_files):
    kind = event.get("type")
    if kind == "contactConnected":
        sx.reply(event["contact"]["contactId"], HELP)
    elif kind == "newChatItems":
        for item in event.get("chatItems", []):
            info, chat_item = item.get("chatInfo", {}), item.get("chatItem", {})
            if info.get("type") != "direct" or chat_item.get("chatDir", {}).get("type") != "directRcv":
                continue
            chat = info["contact"]["contactId"]
            attached = chat_item.get("file")
            text = chat_item.get("content", {}).get("msgContent", {}).get("text", "").strip()
            try:
                if attached and attached.get("fileName", "").lower().endswith((".opml", ".xml")):
                    if DRY_RUN:
                        print("[DRY_RUN] OPML received, not downloaded.")
                    elif attached.get("fileSize", 0) > MAX_DOWNLOAD_BYTES:
                        sx.reply(chat, "The file is too large.")
                    else:
                        os.makedirs(os.path.join(DATA_DIR, "in"), exist_ok=True)
                        path = os.path.join(DATA_DIR, "in", f"{attached['fileId']}_{time.time_ns()}.opml")
                        pending_files[attached["fileId"]] = (chat, path)
                        sx.command(f"/freceive {attached['fileId']} approved_relays=on encrypt=off {path}")
                elif text.startswith("/"):
                    handle_command(sx, db, chat, text)
                else:
                    sx.reply(chat, HELP)
            except (ValueError, OSError, ET.ParseError, RuntimeError) as error:
                db.rollback()
                sx.reply(chat, f"Error: {error}")
    elif kind == "rcvFileComplete":
        file_id = event["chatItem"]["chatItem"].get("file", {}).get("fileId")
        if file_id in pending_files:
            chat, path = pending_files.pop(file_id)
            try:
                with open(path, "rb") as file:
                    answer = import_opml(db, chat, file.read())
                db.commit()
            except (ValueError, OSError, ET.ParseError) as error:
                db.rollback()
                answer = f"Import failed: {error}"
            sx.reply(chat, answer)


# ---------------- Sending articles ----------------

def send_article(sx, db, feed, item):
    text = html_to_text(item["body"], base_url=item["link"])
    title = " ".join(item["title"].split())
    if not title:
        words = text.split()
        title = " ".join(words[:ALERT_WORDS]) + ("…" if len(words) > ALERT_WORDS else "")
    lines = [f"# {title or 'New article'}"]
    date = item["date"].astimezone().strftime("%Y.%m.%d. %H:%M") if item["date"] else "-"
    if feed["mode"] == "alert":
        lines += [f"**Name:** {feed['title']}", f"**Date:** {date}",
                  f"**Link:** {format_url('Jump to article', item['link'])}"]
        if item.get("updated"):
            lines.append("!2 Updated!")
        sx.send(feed["chat"], "\n".join(lines))
        return

    urls = feed_images(item)
    # like Feeder: fullTextByDefault shows the website article, otherwise the feed content
    if feed["mode"] == "full" and item["link"] and "youtube.com" not in item["link"]:
        try:
            full_text, page_images = full_article(item["link"])
            if full_text:
                text, urls = full_text, page_images or urls
        except (ValueError, OSError) as error:
            print(f"Full article failed ({item['link']}): {error}")
    pictures, image_links = [], []
    if not urls and item["link"] and settings(feed)["attrs"].get("fetchOgImages") == "true":
        try:
            urls = [url for url in [og_image(item["link"])] if url]
        except (ValueError, OSError) as error:
            print(f"og:image failed ({item['link']}): {error}")
    for url in urls:
        picture = None if DRY_RUN else prepare_image(url)
        if picture:
            pictures.append(picture)
        else:
            image_links.append(format_url("image", url))
    lines += [f"**Name:** {feed['title']}", f"**Date:** {date}",
              f"**Link:** {format_url('Jump to article', item['link'])}"]
    if item.get("updated"):
        lines.append("!2 Updated!")
    lines.append("")
    message = "\n".join(lines) + "\n" + "\n\n".join([text] + image_links)
    parts = split_text(message.strip())
    if len(parts) > MAX_PARTS:
        parts = parts[:MAX_PARTS]
        parts[-1] += "\n[…]"
    first_id = None
    for index, part in enumerate(parts):
        if len(parts) > 1:
            part += f"\n{index + 1}/{len(parts)}"
        sent_id = sx.send(feed["chat"], part, quoted=first_id)
        first_id = first_id or sent_id
    for path, preview in pictures:
        sx.send(feed["chat"], file_path=path, quoted=first_id, preview=preview)


def check_one_feed(sx, db, chats):
    """Checks at most one due feed, so commands stay responsive."""
    if not chats:
        return
    marks = ",".join("?" * len(chats))
    feed = db.execute(f"SELECT * FROM feeds WHERE chat IN ({marks}) AND next_check<=? AND mode IS NOT 'choose' ORDER BY next_check LIMIT 1",
                      (*chats, time.time())).fetchone()
    if not feed:
        return
    db.execute("UPDATE feeds SET next_check=? WHERE id=?", (time.time() + FEED_CHECK_SECONDS, feed["id"]))
    try:
        title, items = parse_feed(download(feed["url"]), feed["url"])
        if feed["title"] == feed["url"]:
            db.execute("UPDATE feeds SET title=? WHERE id=?", (title, feed["id"]))
            feed = db.execute("SELECT * FROM feeds WHERE id=?", (feed["id"],)).fetchone()
        was_fresh = bool(feed["fresh"])
        if feed["fresh"] and items:
            keep = 0 if feed["fresh"] == 2 else FIRST_ITEMS
            old_items = items if feed["fresh"] == 2 else items[:-keep] if keep else items
            for item in old_items:
                remember_item(db, feed["id"], item)
            db.execute("UPDATE feeds SET fresh=0 WHERE id=?", (feed["id"],))
        start_index = 0
        if not was_fresh:
            seen_indexes = [
                index
                for index, item in enumerate(items)
                if item_is_remembered(db, feed["id"], item)
            ]
            if seen_indexes:
                start_index = seen_indexes[-1] + 1
                for index in range(start_index):
                    if item_is_updated(db, feed["id"], items[index]):
                        start_index = index
                        break
        for item in items[start_index:]:
            updated = item_is_updated(db, feed["id"], item)
            if item_is_remembered(db, feed["id"], item) and not updated:
                continue
            item["updated"] = updated
            global_settings = global_keyword_settings(db, feed["chat"])
            if not item_matches_keywords(feed, item, global_settings):
                remember_item(db, feed["id"], item)
                continue
            queue_article(db, feed, item)
            send_pending_article(sx, db, chats)
        prune_article_keys(db, feed["id"])
        db.execute("UPDATE feeds SET error=NULL WHERE id=?", (feed["id"],))
    except (ValueError, OSError, ET.ParseError, EOFError, RuntimeError, HTTPException) as error:
        print(f"Feed error ({feed['url']}): {error}")
        db.execute("UPDATE feeds SET error=? WHERE id=?", (str(error)[:80], feed["id"]))
    db.commit()


def setup_address(sx):
    try:
        response = sx.command("/show_address")
    except RuntimeError:
        response = sx.command("/address")  # no address yet, create one
    sx.command("/auto_accept on")
    try:
        sx.command(f"/set bot commands {BOT_COMMANDS}")
    except RuntimeError as error:
        print(f"Command menu was not set: {error}")
    print("Bot address:", find_link(response) or "not found, type /sa in simplex-chat")


def main():
    db = open_database()
    sx = None
    chats, last_chat_check, pending_files = set(), 0, {}
    print(f"gossipbot started (DRY_RUN = {DRY_RUN}). Stop with Ctrl+C.")
    while True:
        try:
            if sx is None:
                sx = SimpleX()
                last_chat_check = 0
                if not DRY_RUN:
                    setup_address(sx)
            if time.time() - last_chat_check >= 30:
                chats = sx.ready_chats()
                if not DRY_RUN:
                    remove_old_images()
                last_chat_check = time.time()
            event = sx.next_event()
            if event:
                if event.get("type") == "contactConnected":
                    last_chat_check = 0
                handle_event(sx, db, event, pending_files)
            else:
                if not send_pending_article(sx, db, chats):
                    check_one_feed(sx, db, chats)
        except (OSError, websocket.WebSocketException) as error:
            print(f"Connection error: {error}. Is 'simplex-chat -p 5225' running?")
            sx = None
            time.sleep(10)
        except (RuntimeError, KeyError, ValueError, sqlite3.Error) as error:
            print(f"Error: {error}")
            db.rollback()
            time.sleep(5)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
