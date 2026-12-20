from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
from PySide6.QtGui import QImage

from moments.library import Catalog,Control
from moments.previews import PhotoLoader,decode_photo
from tests.sample import clip


class TestPreviews(unittest.TestCase):
    def test_orientation_and_file_change(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            catalog=Catalog(root/"db")
            catalog.add_source(root)
            for ext in ["jpg","png"]:
                info=Image.Exif()
                info[274]=6
                Image.new("RGB",(51,27),"blue").save(root/("rotated."+ext),exif=info)
            catalog.scan(Control())
            items=catalog.all_items()
            self.assertEqual(len(items),2)
            for item in items:
                f=item.main
                image=decode_photo(f)
                self.assertEqual((image.width(),image.height()),(27,51))
                self.assertGreater(image.pixelColor(23,48).blue(),240)
                Path(f.path).write_bytes(b"changed")
                with self.assertRaises(OSError):
                    decode_photo(f)

    def test_video_poster_decode(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            clip(root/"sample.mov",seconds=1)
            catalog=Catalog(root/"db")
            catalog.add_source(root)
            catalog.scan(Control())
            items=catalog.all_items()
            self.assertEqual(len(items),1)
            image=decode_photo(items[0].main)
            self.assertFalse(image.isNull())
            self.assertEqual((image.width(),image.height()),(480,320))

    def test_cache_bound_and_stale_completion(self):
        loader=PhotoLoader(None,limit=2*40*40*4)
        self.addCleanup(loader.close)
        delivered=[]
        loader.ready.connect(lambda image,error:delivered.append(image))
        loader.current="selected"
        for key in ("selected","older","other","too-large"):
            future=Future()
            loader.jobs[key]=future
            size=80 if key=="too-large" else 40
            future.set_result(QImage(size,size,QImage.Format_RGB32))
            loader.complete(key,future)
        self.assertEqual(len(delivered),1)
        self.assertEqual(set(loader.cache),{"selected","other"})
        self.assertEqual(loader.used,loader.limit)

    def test_cancel_waiting_jobs_and_ignore_late_errors(self):
        loader=PhotoLoader(None)
        self.addCleanup(loader.close)
        delivered=[]
        loader.ready.connect(lambda image,error:delivered.append(error))
        waiting=Future()
        running=Future()
        running.set_running_or_notify_cancel()
        loader.jobs={"pending":waiting,"prior":running}
        loader.select(None)
        self.assertTrue(waiting.cancelled())
        running.set_exception(OSError("no longer active"))
        loader.complete("prior",running)
        self.assertFalse(loader.jobs or delivered)
