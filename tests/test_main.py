"""Процесс плагина: уведомления — постами в канал плагина от его имени; страница отмечается, что открыта (тогда
macOS молчит); говорит он только со страницей хаба; журнал читает с текущего места и после ротации."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from core import journal, reducer

import main
from alerts import Alerts

PAGE = f"http://127.0.0.1:{main.WEB_PORT}"


class FakeMac:
    def __init__(self):
        self.got = []

    def handle(self, a, on, page_open):
        self.got.append((a["id"], on, page_open))

    def status(self, on):
        return {"available": True, "on": on, "problem": None}

    def post(self, a):
        return 0


class PluginTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="notify-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.now, self.posts, self.mac = 1000.0, [], FakeMac()
        self.p = main.Plugin(self.dir, mac=self.mac, put=self.posts.append, clock=lambda: self.now)
        self.p.test = lambda: None

    def test_alerts_go_to_the_plugin_channel_as_the_plugin(self):
        self.p.emit([{"id": "a5", "kind": "reply", "title": "hub отвечает", "text": "готово"}])
        (post,) = self.posts
        self.assertEqual((post["plugin"], post["channel"], post["sender"], post["owner"]),
                         (main.CHANNEL, "plugin", main.NAME, False))
        self.assertEqual(json.loads(post["text"])["id"], "a5")

    def test_macos_is_quiet_while_the_page_checks_in_and_speaks_after_it_goes(self):
        self.assertEqual(self.p.act("/mac/on", PAGE)[0], 200)
        self.assertEqual(self.p.act("/here", PAGE)[0], 200)
        self.p.emit([{"id": "a1", "kind": "reply"}])
        self.now += main.PAGE_ALIVE + 1
        self.p.emit([{"id": "a2", "kind": "reply"}])
        self.assertEqual(self.mac.got, [("a1", True, True), ("a2", True, False)])
        self.assertTrue(main.Settings(os.path.join(self.dir, "notify", "settings.json")).mac())

    def test_only_the_hub_page_may_talk_to_it(self):
        for origin in ("", "https://evil.example", "http://127.0.0.1:9999"):
            self.assertEqual(self.p.act("/mac/on", origin)[0], 403)
        self.assertFalse(self.p.settings.mac())
        self.assertEqual(self.p.act("/status", PAGE), (200, {"available": True, "on": False, "problem": None}))


class FollowerTest(unittest.TestCase):
    def test_new_events_only_and_after_rotation_the_new_journal(self):
        d = tempfile.mkdtemp(prefix="notify-j-")
        self.addCleanup(shutil.rmtree, d, True)
        j = journal.Journal(os.path.join(d, "journal.jsonl"))
        j.append("owner.notify", data={"text": "старое"}, ts=1)
        f = main.Follower(d)
        self.assertEqual(f.events(), ([], False))
        j.append("owner.notify", data={"text": "новое"}, ts=2)
        evs, restarted = f.events()
        self.assertEqual(([e["data"]["text"] for e, _ in evs], restarted), (["новое"], False))
        os.replace(os.path.join(d, "journal.jsonl"), os.path.join(d, "old.jsonl"))
        journal.Journal(os.path.join(d, "journal.jsonl")).append("owner.notify", data={"text": "в новом"}, ts=3)
        self.assertEqual(f.events()[1], True)

    @unittest.skipUnless(main.Hold, "ядро без core.hold: решение принимает свёртка")
    def test_events_of_the_journal_are_folded_in_place_and_none_is_lost(self):
        d = tempfile.mkdtemp(prefix="notify-j-")
        self.addCleanup(shutil.rmtree, d, True)
        path, now = os.path.join(d, "journal.jsonl"), [100.0]
        journal.Journal(path).append("owner.notify", data={"text": "старое"}, ts=1)
        f = main.Follower(d)
        f.hold.clock = lambda: now[0]
        a, got = Alerts(f.state), []

        def write(*evs):   # пишет другой процесс, как ядро
            with open(path, "a", encoding="utf-8") as out:
                out.writelines(json.dumps({"src": "core", "entity": None, **e}) + "\n" for e in evs)

        def read():
            now[0] += 0.5
            evs, restarted = f.events()
            self.assertFalse(restarted)
            for ev, known in evs:
                got.extend(x["text"] for x in a.step(ev, known))

        def signal(seq, text):
            return {"seq": seq, "ts": seq, "type": "owner.notify", "data": {"text": text}}

        with mock.patch.object(reducer, "copy_state", wraps=reducer.copy_state) as copy:
            write(signal(2, "один"))
            read()
            self.assertEqual(got, [])   # последняя строка ждёт одно чтение: за ней может идти отказ
            read()
            self.assertEqual(got, ["один"])
            write(signal(3, "отказано"))
            read()
            write({"seq": 4, "ts": 4, "type": "core.rejected", "data": {"of": 3, "reason": "x"}})
            read()
            write(signal(5, "два"))
            read()
            os.replace(path, os.path.join(d, "old.jsonl"))   # журнал начат заново, пока строка ждала
            journal.Journal(path).append("owner.notify", data={"text": "в новом"}, ts=6)
            read()
        self.assertEqual((got, copy.call_count), (["один", "два"], 0))
        self.assertTrue(f.events()[1])


if __name__ == "__main__":
    unittest.main()
