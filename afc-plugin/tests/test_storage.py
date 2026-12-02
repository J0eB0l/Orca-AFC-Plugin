"""The AFC tab's Files sheet (storage.py): the printer's G-code files and
timelapses with their details and thumbnails, and Print, Download and Delete."""

import base64
import unittest

import fake_orca  # noqa: F401  (OrcaSlicer's orca module, before the plugin's)
from fake_moonraker import FakeMoonraker
from orca_afc import storage
from orca_afc.moonraker import Moonraker
from orca_afc.protocol import AFCError

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 24
JPG = b"\xff\xd8\xff\xe0" + b"\0" * 24


def item(path, modified=1.0, size=100):
    return {"path": path, "modified": modified, "size": size, "permissions": "rw"}


class ValidTest(unittest.TestCase):
    def test_files_the_sheet_lists(self):
        self.assertTrue(storage.valid("gcodes", "benchy.gcode"))
        self.assertTrue(storage.valid("gcodes", "parts/Bracket.GCODE"))
        self.assertTrue(storage.valid("timelapse", "timelapse_benchy.mp4"))

    def test_files_it_does_not(self):
        for root, path in (("gcodes", "../printer.cfg"), ("gcodes", "/etc/passwd.gcode"), ("gcodes", "a/../b.gcode"),
                           ("gcodes", ".thumbs/benchy.gcode"), ("gcodes", "benchy.png"), ("gcodes", "a\\b.gcode"),
                           ("gcodes", ""), ("gcodes", None), ("config", "printer.gcode"),
                           ("timelapse", "benchy.gcode"), ("gcodes", "parts//b.gcode")):
            self.assertFalse(storage.valid(root, path), (root, path))

    def test_logs(self):
        self.assertTrue(storage.valid_log("AFC.log"))
        self.assertTrue(storage.valid_log("klippylogs/AFC.log"))
        for path in ("../AFC.log", "/AFC.log", "AFC.cfg", "a/../AFC.log", None):
            self.assertFalse(storage.valid_log(path), path)


class ListingTest(unittest.TestCase):
    def test_newest_first_without_hidden_or_other_files(self):
        rows = storage.listing([item("old.gcode", 1.0), item(".thumbs/old-32x32.png", 1.0), item("new.gcode", 5.0, 2048),
                                item("parts/mid.gcode", 3.0), item("notes.txt", 9.0), "junk"], "gcodes")
        self.assertEqual([row["path"] for row in rows], ["new.gcode", "parts/mid.gcode", "old.gcode"])
        self.assertEqual(rows[0], {"path": "new.gcode", "name": "new.gcode", "modified": 5.0, "size": 2048})
        self.assertEqual(rows[1]["name"], "mid.gcode")

    def test_at_most_listed(self):
        rows = storage.listing([item("f%d.gcode" % i, float(i)) for i in range(storage.LISTED + 5)], "gcodes")
        self.assertEqual(len(rows), storage.LISTED)
        self.assertEqual(rows[0]["path"], "f%d.gcode" % (storage.LISTED + 4))

    def test_not_a_list(self):
        self.assertEqual(storage.listing(None, "gcodes"), [])


class DetailsTest(unittest.TestCase):
    THUMBS = [{"width": 32, "relative_path": ".thumbs/b-32x32.png"},
              {"width": 300, "relative_path": ".thumbs/b-300x300.png"},
              {"width": 96, "relative_path": ".thumbs/b-96x96.png"}]

    def test_the_narrowest_wide_enough(self):
        self.assertEqual(storage.thumb_of({"thumbnails": self.THUMBS}, "parts/b.gcode"), "parts/.thumbs/b-96x96.png")

    def test_else_the_widest(self):
        self.assertEqual(storage.thumb_of({"thumbnails": self.THUMBS[:1]}, "b.gcode"), ".thumbs/b-32x32.png")

    def test_none(self):
        self.assertEqual(storage.thumb_of({}, "b.gcode"), "")
        self.assertEqual(storage.thumb_of({"thumbnails": [{"width": 96}]}, "b.gcode"), "")

    def test_details(self):
        self.assertEqual(storage.details({"estimated_time": 4321.7, "filament_weight_total": 14.26,
                                          "thumbnails": self.THUMBS}, "b.gcode"),
                         {"time": 4321, "weight": 14.3, "thumb": ".thumbs/b-96x96.png"})
        self.assertEqual(storage.details({"estimated_time": True, "filament_weight_total": -1}, "b.gcode"),
                         {"time": 0, "weight": 0.0, "thumb": ""})
        self.assertEqual(storage.details(None, "b.gcode"), {"time": 0, "weight": 0.0, "thumb": ""})


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMoonraker()
        self.addCleanup(self.fake.close)
        self.client = Moonraker(self.fake.url)
        self.files = storage.Files()

    def test_gcode_rows_with_their_details(self):
        self.fake.listed["gcodes"] = [item("benchy.gcode", 5.0), item("cube.gcode", 3.0)]
        self.fake.metadata["benchy.gcode"] = {"estimated_time": 600, "filament_weight_total": 4.0,
                                              "thumbnails": [{"width": 300, "relative_path": ".thumbs/benchy.png"}]}
        rows = self.files.list(self.client, "gcodes")
        self.assertEqual([(r["path"], r["time"], r["weight"], r["thumb"], r["known"]) for r in rows],
                         [("benchy.gcode", 600, 4.0, ".thumbs/benchy.png", True), ("cube.gcode", 0, 0.0, "", True)])
        self.assertEqual(rows[0]["key"], "benchy.gcode@5")
        # The metadata is read once for each version of a file.
        self.files.list(self.client, "gcodes")
        self.assertEqual(self.fake.paths().count("/server/files/metadata"), 2)
        self.fake.listed["gcodes"][0] = item("benchy.gcode", 6.0)
        self.files.list(self.client, "gcodes")
        self.assertEqual(self.fake.paths().count("/server/files/metadata"), 3)

    def test_the_rest_come_with_the_next_lists(self):
        self.fake.listed["gcodes"] = [item("f%02d.gcode" % i, float(i)) for i in range(storage.DETAILS + 5)]
        rows = self.files.list(self.client, "gcodes")
        self.assertEqual(sum(r["known"] for r in rows), storage.DETAILS)
        self.assertFalse(rows[-1]["known"])
        self.assertTrue(all(r["known"] for r in self.files.list(self.client, "gcodes")))

    def test_thumbnails(self):
        self.fake.listed["gcodes"] = [item("a.gcode", 3.0), item("parts/b.gcode", 2.0), item("c.gcode", 1.0)]
        self.fake.metadata["a.gcode"] = {"thumbnails": [{"width": 300, "relative_path": ".thumbs/a.png"}]}
        self.fake.metadata["parts/b.gcode"] = {"thumbnails": [{"width": 300, "relative_path": ".thumbs/b.jpg"}]}
        self.fake.stored[".thumbs/a.png"] = PNG
        self.fake.stored["parts/.thumbs/b.jpg"] = JPG
        keys = [row["key"] for row in self.files.list(self.client, "gcodes")]
        thumbs = self.files.thumbs(self.client, keys + ["unknown@1", 7])
        self.assertEqual(thumbs, {keys[0]: "data:image/png;base64," + base64.b64encode(PNG).decode(),
                                  keys[1]: "data:image/jpeg;base64," + base64.b64encode(JPG).decode(),
                                  keys[2]: ""})
        # Read once.
        reads = len(self.fake.requests)
        self.files.thumbs(self.client, keys)
        self.assertEqual(len(self.fake.requests), reads)

    def test_a_thumbnail_too_big_or_missing_is_left_out(self):
        self.fake.listed["gcodes"] = [item("a.gcode"), item("b.gcode")]
        self.fake.metadata["a.gcode"] = {"thumbnails": [{"width": 300, "relative_path": ".thumbs/a.png"}]}
        self.fake.metadata["b.gcode"] = {"thumbnails": [{"width": 300, "relative_path": ".thumbs/b.png"}]}
        self.fake.stored[".thumbs/a.png"] = PNG + b"\0" * storage.THUMB_MAX
        keys = [row["key"] for row in self.files.list(self.client, "gcodes")]
        self.assertEqual(self.files.thumbs(self.client, keys), {keys[0]: "", keys[1]: ""})

    def test_at_most_thumbs_a_call(self):
        self.fake.listed["gcodes"] = [item("f%02d.gcode" % i, float(i)) for i in range(storage.THUMBS + 3)]
        for i in range(storage.THUMBS + 3):
            self.fake.metadata["f%02d.gcode" % i] = {"thumbnails": [{"width": 300, "relative_path": "f%02d.png" % i}]}
        keys = [row["key"] for row in self.files.list(self.client, "gcodes")]
        self.assertEqual(len(self.files.thumbs(self.client, keys)), storage.THUMBS)
        self.assertEqual(len(self.files.thumbs(self.client, keys)), storage.THUMBS + 3)

    def test_timelapses_with_their_previews(self):
        self.fake.listed["timelapse"] = [item("timelapse_a.mp4", 2.0), item("timelapse_a.jpg", 2.0),
                                         item("timelapse_b.mkv", 1.0)]
        self.fake.served[("timelapse", "timelapse_a.jpg")] = JPG
        rows = self.files.list(self.client, "timelapse")
        self.assertEqual([(r["path"], r["thumb"]) for r in rows], [("timelapse_a.mp4", "timelapse_a.jpg"),
                                                                   ("timelapse_b.mkv", "")])
        self.assertEqual(self.files.thumbs(self.client, [r["key"] for r in rows]),
                         {rows[0]["key"]: "data:image/jpeg;base64," + base64.b64encode(JPG).decode(), rows[1]["key"]: ""})

    def test_no_timelapse_root(self):
        self.assertEqual(self.files.list(self.client, "timelapse"), [])

    def test_errors(self):
        with self.assertRaisesRegex(AFCError, "invalid path"):
            self.files.list(self.client, "gcodes")
        with self.assertRaisesRegex(AFCError, "No such folder"):
            self.files.list(self.client, "config")


class ActionsTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMoonraker()
        self.addCleanup(self.fake.close)
        self.fake.objects = {"print_stats": {"state": "standby"}}
        self.client = Moonraker(self.fake.url)

    def test_print(self):
        storage.start(self.client, "parts/benchy.gcode")
        self.assertEqual(self.fake.started, ["parts/benchy.gcode"])

    def test_not_while_printing(self):
        self.fake.objects["print_stats"]["state"] = "paused"
        with self.assertRaisesRegex(AFCError, "printing"):
            storage.start(self.client, "benchy.gcode")
        self.assertEqual(self.fake.started, [])

    def test_print_only_a_gcode_file(self):
        with self.assertRaisesRegex(AFCError, "No such file"):
            storage.start(self.client, "../printer.cfg")

    def test_delete(self):
        self.fake.listed["gcodes"] = [item("parts/benchy 2.gcode"), item("cube.gcode")]
        storage.delete(self.client, "gcodes", "parts/benchy 2.gcode")
        self.assertEqual(self.fake.listed["gcodes"], [item("cube.gcode")])

    def test_delete_a_video_and_its_preview(self):
        self.fake.listed["timelapse"] = [item("t_a.mp4"), item("t_a.jpg"), item("t_b.mp4")]
        storage.delete(self.client, "timelapse", "t_a.mp4")
        storage.delete(self.client, "timelapse", "t_b.mp4")  # no preview
        self.assertEqual(self.fake.listed["timelapse"], [])

    def test_delete_errors(self):
        with self.assertRaisesRegex(AFCError, "No such file"):
            storage.delete(self.client, "config", "printer.cfg")
        self.fake.listed["gcodes"] = []
        with self.assertRaisesRegex(AFCError, "Invalid file path"):
            storage.delete(self.client, "gcodes", "gone.gcode")

    def test_download_address(self):
        url = self.fake.url + "/server/files/gcodes/parts/benchy%202.gcode"
        self.assertEqual(storage.file_url(self.client, "gcodes", "parts/benchy 2.gcode"), url)
        self.fake.oneshot = "ab/c"
        self.assertEqual(storage.file_url(self.client, "gcodes", "parts/benchy 2.gcode"), url + "?token=ab%2Fc")


if __name__ == "__main__":
    unittest.main()
