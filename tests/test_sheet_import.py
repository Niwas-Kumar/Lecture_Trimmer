import tempfile
import unittest
from pathlib import Path

from lecture_trimmer.server import sheet_import

PASTED = ("faculty_name\tchapter\tlecturetype\tlecture_starttime\tvideo_duration\tdownloadable_url\n"
          "Manish Raj Sir\tRay Optics\tLIVE\t31 Jan, 2026, 8:00 AM\t5,905\thttps://d.cloudfront.net/a/a_720p.mp4\n"
          "\n"
          "Manish Raj Sir\tWave Optics\tLIVE\t17 Feb, 2026, 8:30 AM\t8,690\thttps://d.cloudfront.net/b/b_720p.mp4\n")


class SheetImportTests(unittest.TestCase):
    def test_copied_rows_keep_order_and_chapter(self):
        rows = sheet_import.parse_rows(PASTED)
        self.assertEqual([r["url"].split("/")[-1] for r in rows], ["a_720p.mp4", "b_720p.mp4"])
        self.assertEqual([r["chapter"] for r in rows], ["Ray Optics", "Wave Optics"])
        self.assertEqual(rows[0]["faculty"], "Manish Raj Sir")
        self.assertEqual(rows[1]["date"], "17 Feb, 2026, 8:30 AM")

    def test_csv_and_bare_link_lists(self):
        csv_text = 'chapter,link\n"Optics, part 1",https://x.net/1.mp4\n'
        self.assertEqual(sheet_import.parse_rows(csv_text)[0]["chapter"], "Optics, part 1")
        bare = "https://x.net/1.mp4\nhttps://x.net/2.mp4"
        self.assertEqual(len(sheet_import.parse_rows(bare)), 2)

    def test_no_links_is_a_clear_error(self):
        with self.assertRaises(sheet_import.SheetError):
            sheet_import.parse_rows("chapter\tdate\nOptics\ttoday")

    def test_order_file_for_joining(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = sheet_import.save_order(sheet_import.parse_rows(PASTED), Path(tmp))
            self.assertIn("ray-optics", path.name)
            self.assertIn('"url"', path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
