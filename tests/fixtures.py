import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

GPX = b"""<gpx xmlns="urn:example"><trk><trkseg>
<trkpt lat="40" lon="-3"><ele>670</ele><time>2025-01-05T13:00:00Z</time></trkpt>
<trkpt lat="41" lon="-4"><time>2025-01-05T13:00:05Z</time><extensions><hr>143</hr></extensions></trkpt>
</trkseg></trk></gpx>"""


def make_zip(
    path, date="Jan 5, 2025, 1:00:00 PM", *, athlete=42, track=GPX, title="Run, hills", exported=None
):
    with ZipFile(path, "w") as z:
        z.writestr("profile.csv", f"Athlete ID,Email,First Name\n{athlete},,Test")
        z.writestr(
            ZipInfo("activities.csv", exported) if exported else "activities.csv",
            "Activity ID,Activity Date,Activity Type,Activity Name,"
            "Distance,Elapsed Time,Filename,Distance,Elapsed Time,Gear,Activity Gear,Media,Tag\n"
            f'17,"{date}",Run,"{title}",1.3,100,activities/a.gpx,1302.7,101,12,Blue,|media/a.jpg,run|race',
        )
        z.writestr("activities/a.gpx", track)
        z.writestr("media/a.jpg", b"sample")
        z.writestr("extra.csv", "New Column\nx\n")
        z.writestr("messaging.json", '{"messages":[{"createdAt":1720251200619}]}')


class TemporaryProject(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(folder))
        self.enterContext(redirect_stdout(StringIO()))
        self.path = Path("test.zip")
        make_zip(self.path)
