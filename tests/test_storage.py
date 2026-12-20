import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QLockFile

from moments.library import Catalog
from moments.storage import application_data,check_catalog,prepare_folder,_copy_to_other_disk


class TestPortableStorage(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.old=self.root/"Local"/"MomentsPhoto"
        self.install=self.root/"我的图库"
        self.entry=self.install/"_internal"/"main.py"
        self.entry.parent.mkdir(parents=True)
        self.data=self.install/"data"
        self.catalog=Catalog(self.old)
        self.catalog.new_label("album","旧相册")
        for name in ("thumbnails/image.jpg","归档记录/清单.csv","last-target.txt"):
            p=self.old/name
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(b"preserved")

    def test_adopt_and_relocate(self):
        with patch.dict(os.environ,{"LOCALAPPDATA":str(self.old.parent)}):
            counts=check_catalog(self.old)
            self.assertEqual(application_data(self.entry),self.data)
            self.assertFalse(self.old.exists())
            self.assertEqual(check_catalog(self.data),counts)
            self.assertEqual(Catalog(self.data).labels()[0][2],"旧相册")
            for name in ("thumbnails/image.jpg","归档记录/清单.csv","last-target.txt"):
                self.assertEqual((self.data/name).read_bytes(),b"preserved")
            moved=self.install.rename(self.root/"另一个位置")
            self.assertEqual(application_data(moved/"_internal/main.py"),moved/"data")
            self.assertFalse(self.old.exists())

    def test_lock_blocks_move(self):
        lock=QLockFile(str(self.old/"application.lock"))
        self.assertTrue(lock.tryLock(0))
        try:
            with self.assertRaises(ValueError):
                prepare_folder(self.install,self.old)
            self.assertTrue((self.old/"library.sqlite3").exists())
            self.assertFalse(self.data.exists())
        finally:
            lock.unlock()

    def test_existing_data_takes_priority(self):
        other=Catalog(self.data)
        other.new_label("album","独立图库")
        self.assertEqual(prepare_folder(self.install,self.old),self.data)
        self.assertEqual(other.labels()[0][2],"独立图库")
        self.assertEqual(self.catalog.labels()[0][2],"旧相册")

    def test_corrupt_database_not_moved(self):
        (self.old/"library.sqlite3").write_bytes(b"broken database")
        with self.assertRaises(sqlite3.Error):
            prepare_folder(self.install,self.old)
        self.assertFalse(self.data.exists())
        self.assertTrue((self.old/"library.sqlite3").is_file())

    def test_roll_back_failed_check(self):
        with patch("moments.storage.check_catalog",side_effect=[(1,),(2,)]):
            with self.assertRaises(ValueError):
                prepare_folder(self.install,self.old)
        self.assertFalse(self.data.exists())
        self.assertEqual(self.catalog.labels()[0][2],"旧相册")

    def test_cross_volume_copy(self):
        counts=check_catalog(self.old)
        _copy_to_other_disk(self.old,self.data,counts)
        self.assertEqual(check_catalog(self.data),counts)
        self.assertTrue(self.old.exists())

    def test_source_checkout_is_separate(self):
        with patch.dict(os.environ,{"LOCALAPPDATA":str(self.old.parent)}):
            self.assertEqual(application_data(self.install/"main.py"),self.data)
            self.assertTrue(self.old.exists())
