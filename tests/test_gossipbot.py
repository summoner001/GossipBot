import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import gossipbot


class FakeSimpleX:
    def __init__(self):
        self.replies = []

    def reply(self, chat, text):
        self.replies.append((chat, text))

    def send(self, chat, text, quoted=None, file_path=None, preview=None):
        self.replies.append((chat, text))
        return None


class GossipBotTests(unittest.TestCase):
    def setUp(self):
        self.db = gossipbot.open_database()

    def tearDown(self):
        self.db.close()

    def test_keyword_normalization_and_matching(self):
        feed = {
            "opml": '{"attrs": {"WhitelistKeywords": "Pelda, politika, pelda"}, "folder": ""}'
        }
        item = {
            "title": "A pelda",
            "tags": ["Politika"],
            "body": "",
            "link": "https://example.com/article",
        }
        self.assertTrue(gossipbot.item_matches_keywords(feed, item))
        self.assertEqual(gossipbot.normalize_keywords("Pelda, politika, pelda"), "pelda, politika")

    def test_list_shows_feed_and_global_keyword_values(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        self.db.execute(
            "UPDATE feeds SET opml=? WHERE id=?",
            ('{"attrs": {"WhitelistKeywords": "pelda, politika"}, "folder": ""}', feed_id),
        )
        gossipbot.set_global_keyword_setting(self.db, 1, "BlacklistSetting", "spam, reklám")
        listing = gossipbot.list_feeds(self.db, 1)
        self.assertIn("[whitelist: pelda, politika]", listing)
        self.assertIn("Global blacklist: spam, reklám", listing)

    def test_feed_mode_and_keyword_removal_commands(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        sx = FakeSimpleX()
        gossipbot.handle_command(sx, self.db, 1, f"/sub {feed_id} website")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        self.assertEqual(feed["mode"], "full")
        self.assertIn("website", sx.replies[-1][1])

        gossipbot.handle_command(sx, self.db, 1, f"/whitelist {feed_id} pelda, politika")
        gossipbot.handle_command(sx, self.db, 1, f"/whitelist {feed_id} remove")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        self.assertEqual(gossipbot.settings(feed)["attrs"]["WhitelistKeywords"], "")

    def test_unsubscribe_removes_feed_and_feed_level_keywords(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        data = gossipbot.settings(feed)
        data["attrs"]["WhitelistKeywords"] = "pelda"
        data["attrs"]["BlacklistKeywords"] = "spam"
        self.db.execute("UPDATE feeds SET opml=? WHERE id=?", (gossipbot.json.dumps(data), feed_id))
        self.db.commit()

        sx = FakeSimpleX()
        gossipbot.handle_command(sx, self.db, 1, f"/unsub {feed_id}")

        self.assertIsNone(
            self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        )
        self.assertEqual(
            self.db.execute("SELECT * FROM article_keys WHERE feed=?", (feed_id,)).fetchall(),
            [],
        )

    def test_pending_articles_are_bounded_per_feed_and_retried(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        for index in range(gossipbot.MAX_PENDING_PER_FEED + 1):
            item = {
                "guid": f"article-{index}",
                "title": f"Article {index}",
                "link": f"https://example.com/article-{index}",
                "body": "",
                "date": None,
                "media": [],
                "tags": [],
            }
            gossipbot.queue_article(self.db, feed, item)

        pending = self.db.execute(
            "SELECT guid FROM pending_articles WHERE feed=? ORDER BY guid",
            (feed_id,),
        ).fetchall()
        self.assertEqual(len(pending), gossipbot.MAX_PENDING_PER_FEED)
        self.assertNotIn("article-0", [row["guid"] for row in pending])

        with patch.object(gossipbot, "send_article") as send:
            sx = FakeSimpleX()
            self.assertTrue(gossipbot.send_pending_article(sx, self.db))
        send.assert_called_once()
        self.assertIn("1 older article(s) were skipped", sx.replies[-1][1])
        self.assertIn("MAX_PENDING_PER_FEED=100", sx.replies[-1][1])
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM pending_articles WHERE feed=?", (feed_id,)
            ).fetchone()[0],
            gossipbot.MAX_PENDING_PER_FEED - 1,
        )
        stored_keys = {
            row["identifier"]
            for row in self.db.execute(
                "SELECT identifier FROM article_keys WHERE feed=?", (feed_id,)
            ).fetchall()
        }
        self.assertIn("article-1", stored_keys)
        self.assertTrue(any(key.startswith("url:") for key in stored_keys))
        self.assertTrue(any(key.startswith("hash:") for key in stored_keys))

    def test_pending_article_waits_for_ready_chat(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        item = {
            "guid": "article-1",
            "title": "Article 1",
            "link": "https://example.com/article-1",
            "body": "",
            "date": None,
            "media": [],
            "tags": [],
        }
        gossipbot.queue_article(self.db, feed, item)

        with self.assertRaisesRegex(RuntimeError, "not ready for SMP delivery"):
            gossipbot.send_pending_article(FakeSimpleX(), self.db, ready_chats=set())

        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM pending_articles WHERE feed=?", (feed_id,)
            ).fetchone()[0],
            1,
        )

    def test_feed_check_starts_after_last_seen_article(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        self.db.execute("UPDATE feeds SET fresh=0 WHERE id=?", (feed_id,))
        self.db.execute(
            "INSERT INTO article_keys(feed, identifier) VALUES(?, ?)", (feed_id, "middle")
        )
        self.db.commit()
        items = [
            {
                "guid": "old",
                "title": "Old",
                "link": "https://example.com/old",
                "body": "",
                "date": None,
                "media": [],
                "tags": [],
            },
            {
                "guid": "middle",
                "title": "Middle",
                "link": "https://example.com/middle",
                "body": "",
                "date": None,
                "media": [],
                "tags": [],
            },
            {
                "guid": "new",
                "title": "New",
                "link": "https://example.com/new",
                "body": "",
                "date": None,
                "media": [],
                "tags": [],
            },
        ]

        with (
            patch.object(gossipbot, "download", return_value=b""),
            patch.object(gossipbot, "parse_feed", return_value=("Test", items)),
            patch.object(gossipbot, "send_pending_article", return_value=True),
        ):
            gossipbot.check_one_feed(FakeSimpleX(), self.db, {1})

        pending = self.db.execute(
            "SELECT guid FROM pending_articles WHERE feed=?", (feed_id,)
        ).fetchall()
        self.assertEqual([row["guid"] for row in pending], ["new"])

    def test_simplex_send_accepts_response_without_item_id(self):
        sx = object.__new__(gossipbot.SimpleX)
        sx.command = unittest.mock.Mock(return_value={"chatItems": []})

        with patch.object(gossipbot, "DRY_RUN", False):
            self.assertIsNone(sx.send(1, "test"))

    def test_article_keys_are_bounded_per_feed(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        for index in range(gossipbot.MAX_ARTICLE_KEYS_PER_FEED + 5):
            self.db.execute(
                "INSERT INTO article_keys(feed, identifier) VALUES(?, ?)", (feed_id, f"article-{index}")
            )
        self.db.commit()

        gossipbot.prune_article_keys(self.db, feed_id)
        self.db.commit()

        rows = self.db.execute(
            "SELECT identifier FROM article_keys WHERE feed=? ORDER BY identifier", (feed_id,)
        ).fetchall()
        self.assertEqual(len(rows), gossipbot.MAX_ARTICLE_KEYS_PER_FEED)
        self.assertNotIn("article-0", [row["identifier"] for row in rows])

    def test_updated_article_with_new_guid_is_not_queued_again(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        first = {
            "guid": "old-guid",
            "title": "Article",
            "link": "https://Example.com/article?utm_source=feed#section",
            "body": "",
            "date": None,
            "media": [],
            "tags": [],
        }
        updated = dict(first, guid="new-guid")

        self.assertTrue(gossipbot.queue_article(self.db, feed, first))
        self.assertFalse(gossipbot.queue_article(self.db, feed, updated))

    def test_canonical_url_and_content_hash_are_stable_keys(self):
        feed = {"opml": ""}
        item = {
            "guid": "guid",
            "title": "  Article Title ",
            "link": "https://Example.com/article?fbclid=tracking&utm_source=rss",
            "body": "",
            "date": None,
            "media": [],
            "tags": [],
        }
        keys = gossipbot.item_keys(feed, item)

        self.assertIn("url:https://example.com/article", keys)
        self.assertTrue(any(key.startswith("hash:") for key in keys))

    def test_changed_article_is_marked_updated_without_changing_base_format(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        feed = self.db.execute("SELECT * FROM feeds WHERE id=?", (feed_id,)).fetchone()
        item = {
            "guid": "guid",
            "title": "Article",
            "link": "https://example.com/article",
            "body": "Original",
            "date": None,
            "media": [],
            "tags": [],
            "updated": True,
        }
        gossipbot.remember_item(self.db, feed_id, item)
        item["body"] = "Updated"
        item["updated"] = gossipbot.item_is_updated(self.db, feed_id, item)

        sx = FakeSimpleX()
        feed = dict(feed)
        feed["mode"] = "alert"
        gossipbot.send_article(sx, self.db, feed, item)

        self.assertTrue(item["updated"])
        self.assertIn("**Name:** Test", sx.replies[0][1])
        self.assertIn("**Date:** -", sx.replies[0][1])
        self.assertIn("**Link:**", sx.replies[0][1])
        self.assertIn("!2 Updated!", sx.replies[0][1])

    def test_article_keys_expire_after_retention_window(self):
        feed_id = gossipbot.add_feed(self.db, 1, "https://example.com/feed", "Test")
        self.db.execute(
            "INSERT INTO article_keys(feed, identifier, stored_at) VALUES(?, ?, ?)",
            (feed_id, "expired", time.time() - (gossipbot.ARTICLE_KEY_RETENTION_DAYS + 1) * 86400),
        )
        self.db.execute(
            "INSERT INTO article_keys(feed, identifier, stored_at) VALUES(?, ?, ?)",
            (feed_id, "recent", time.time()),
        )
        self.db.commit()

        gossipbot.prune_article_keys(self.db, feed_id)

        keys = [
            row["identifier"]
            for row in self.db.execute(
                "SELECT identifier FROM article_keys WHERE feed=?", (feed_id,)
            ).fetchall()
        ]
        self.assertEqual(keys, ["recent"])

    def test_unsubscribe_all_preserves_global_keywords(self):
        first_id = gossipbot.add_feed(self.db, 1, "https://example.com/first", "First")
        second_id = gossipbot.add_feed(self.db, 1, "https://example.com/second", "Second")
        gossipbot.set_global_keyword_setting(self.db, 1, "WhitelistSetting", "pelda")
        gossipbot.set_global_keyword_setting(self.db, 1, "BlacklistSetting", "spam")
        self.db.execute("INSERT INTO article_keys(feed, identifier) VALUES(?, ?)", (first_id, "one"))
        self.db.execute("INSERT INTO article_keys(feed, identifier) VALUES(?, ?)", (second_id, "two"))
        self.db.commit()

        sx = FakeSimpleX()
        gossipbot.handle_command(sx, self.db, 1, "/unsub ALL")

        self.assertEqual(self.db.execute("SELECT * FROM feeds WHERE chat=1").fetchall(), [])
        self.assertEqual(self.db.execute("SELECT * FROM article_keys").fetchall(), [])
        self.assertEqual(
            gossipbot.global_keyword_settings(self.db, 1),
            {"WhitelistSetting": "pelda", "BlacklistSetting": "spam"},
        )
        self.assertIn("Unsubscribed all feeds.", sx.replies[-1][1])
        self.assertIn("/clearall", sx.replies[-1][1])

    def test_clearall_only_clears_the_current_chat(self):
        current_feed = gossipbot.add_feed(self.db, 1, "https://example.com/current", "Current")
        other_feed = gossipbot.add_feed(self.db, 2, "https://example.com/other", "Other")
        gossipbot.set_global_keyword_setting(self.db, 1, "WhitelistSetting", "pelda")
        gossipbot.set_global_keyword_setting(self.db, 2, "BlacklistSetting", "spam")
        self.db.execute("INSERT INTO article_keys(feed, identifier) VALUES(?, ?)", (current_feed, "current"))
        self.db.execute("INSERT INTO article_keys(feed, identifier) VALUES(?, ?)", (other_feed, "other"))
        self.db.execute("INSERT INTO folders(chat, name) VALUES(?, ?)", (1, "Folder"))
        self.db.commit()

        sx = FakeSimpleX()
        gossipbot.handle_command(sx, self.db, 1, "/clearall")

        self.assertEqual(self.db.execute("SELECT * FROM feeds WHERE chat=1").fetchall(), [])
        self.assertEqual(self.db.execute("SELECT * FROM article_keys WHERE feed=?", (current_feed,)).fetchall(), [])
        self.assertEqual(self.db.execute("SELECT * FROM folders WHERE chat=1").fetchall(), [])
        self.assertEqual(gossipbot.global_keyword_settings(self.db, 1), {})
        self.assertIsNotNone(
            self.db.execute("SELECT * FROM feeds WHERE id=?", (other_feed,)).fetchone()
        )
        self.assertEqual(
            gossipbot.global_keyword_settings(self.db, 2),
            {"BlacklistSetting": "spam"},
        )

    def test_opml_import_and_export_keywords(self):
        opml = b'''<opml version="1.1"><body>
<GossipBot:WhitelistSetting="pelda, politika"/>
<GossipBot:BlacklistSetting="spam"/>
<outline title="Test" type="rss" xmlUrl="https://example.com/feed"
 GossipBot:WhitelistKeywords="pelda" GossipBot:BlackistKeywords="spam"/>
</body></opml>'''
        result = gossipbot.import_opml(self.db, 1, opml)
        self.assertIn("Global keyword settings imported", result)
        self.assertEqual(
            gossipbot.global_keyword_settings(self.db, 1)["WhitelistSetting"],
            "pelda, politika",
        )

        with tempfile.TemporaryDirectory() as directory:
            old_data_dir = gossipbot.DATA_DIR
            gossipbot.DATA_DIR = directory
            try:
                path = Path(gossipbot.export_opml(self.db, 1))
                exported = path.read_text(encoding="utf-8")
                self.assertIn("GossipBot:WhitelistSetting value=", exported)
                self.assertIn("GossipBot:WhitelistKeywords=", exported)
            finally:
                gossipbot.DATA_DIR = old_data_dir


if __name__ == "__main__":
    unittest.main()
