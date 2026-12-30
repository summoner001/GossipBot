import tempfile
import unittest
from pathlib import Path

import gossipbot


class FakeSimpleX:
    def __init__(self):
        self.replies = []

    def reply(self, chat, text):
        self.replies.append((chat, text))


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
            self.db.execute("SELECT * FROM seen WHERE feed=?", (feed_id,)).fetchall(),
            [],
        )

    def test_unsubscribe_all_preserves_global_keywords(self):
        first_id = gossipbot.add_feed(self.db, 1, "https://example.com/first", "First")
        second_id = gossipbot.add_feed(self.db, 1, "https://example.com/second", "Second")
        gossipbot.set_global_keyword_setting(self.db, 1, "WhitelistSetting", "pelda")
        gossipbot.set_global_keyword_setting(self.db, 1, "BlacklistSetting", "spam")
        self.db.execute("INSERT INTO seen(feed, guid) VALUES(?, ?)", (first_id, "one"))
        self.db.execute("INSERT INTO seen(feed, guid) VALUES(?, ?)", (second_id, "two"))
        self.db.commit()

        sx = FakeSimpleX()
        gossipbot.handle_command(sx, self.db, 1, "/unsub ALL")

        self.assertEqual(self.db.execute("SELECT * FROM feeds WHERE chat=1").fetchall(), [])
        self.assertEqual(self.db.execute("SELECT * FROM seen").fetchall(), [])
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
        self.db.execute("INSERT INTO seen(feed, guid) VALUES(?, ?)", (current_feed, "current"))
        self.db.execute("INSERT INTO seen(feed, guid) VALUES(?, ?)", (other_feed, "other"))
        self.db.execute("INSERT INTO folders(chat, name) VALUES(?, ?)", (1, "Folder"))
        self.db.commit()

        sx = FakeSimpleX()
        gossipbot.handle_command(sx, self.db, 1, "/clearall")

        self.assertEqual(self.db.execute("SELECT * FROM feeds WHERE chat=1").fetchall(), [])
        self.assertEqual(self.db.execute("SELECT * FROM seen WHERE feed=?", (current_feed,)).fetchall(), [])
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
