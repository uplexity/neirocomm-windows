"""Offline activation tests. Never contact the user's running app or Telegram."""
from pathlib import Path
import os
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QSystemTrayIcon

import launcher_update as update
import native_window
import main
from main import tray_activation


class IconTests(unittest.TestCase):
    def test_transparent_brand_mark_at_every_windows_size(self):
        folder = Path(__file__).resolve().parent / "installer"
        data = (folder / "neirocomm.ico").read_bytes()
        sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
        self.assertEqual(struct.unpack_from("<HHH", data), (0, 1, len(sizes)))
        for index, size in enumerate(sizes):
            width, height, _, _, _, bits, count, offset = struct.unpack_from("<BBBBHHII", data, 6 + index*16)
            self.assertEqual((width or 256, height or 256, bits), (size, size, 32))
            frame = data[offset:offset+count]
            if size<256:
                stride = ((size+31)//32)*4
                self.assertEqual(struct.unpack_from("<IIIHH", frame), (40, size, size*2, 1, 32))
                self.assertEqual(count, 40+size*(4*size+stride))
                mask=frame[40+4*size*size:]
                for row in range(size):
                    for x in range(size):
                        self.assertEqual(bool(mask[row*stride+x//8] & (128>>(x%8))),
                                         frame[40+4*(row*size+x)+3]==0)
            single = struct.pack("<HHHBBBBHHII", 0,1,1,width,height,0,0,1,32,count,22) + frame
            image = QImage.fromData(single, "ico")
            self.assertEqual((image.width(), image.height()), (size, size))
            self.assertTrue(image.hasAlphaChannel())
            self.assertEqual(image.pixelColor(size//2, size//2).alpha(), 0)
            self.assertGreater(image.pixelColor(size//4, size//4).lightness(), 175)
            if size == 256:
                logo = QImage(str(folder / "assets" / "logo-black.png"))
                self.assertEqual(logo.size(), image.size())
                self.assertEqual(image.convertToFormat(QImage.Format.Format_Alpha8),
                                 logo.convertToFormat(QImage.Format.Format_Alpha8))


class ActivationTests(unittest.TestCase):
    def test_startup_and_manual_window_activation(self):
        for arg,visible in (("--startup",False),("--startup-window",True),("",True)):
            for has_session in (False,True):
                with self.subTest(arg=arg,has_session=has_session), patch.object(main.sys,"argv",["neirocomm"]+([arg] if arg else [])), \
                     patch.multiple(main,QApplication=Mock(),icon=Mock(),QLockFile=Mock(),Vault=Mock(),
                                    Runtime=Mock(),QTimer=Mock(),QMenu=Mock(),QSystemTrayIcon=Mock(),
                                    upgrade_installed=Mock(return_value=True),request_focus=Mock()):
                    runtime=main.Runtime.return_value
                    runtime.host.clients.has_session=has_session
                    main.main()
                    main.Runtime.assert_called_once()
                    main.QSystemTrayIcon.return_value.show.assert_called_once()
                    if visible:
                        main.QTimer.singleShot.assert_called_once_with(0,runtime.open)
                    else:
                        main.QTimer.singleShot.assert_not_called()
                        runtime.open.assert_not_called()
                    main.QLockFile.return_value.tryLock.return_value=False
                    main.main()
                    self.assertEqual(main.request_focus.called,not arg)

    def test_tray_clicks_but_not_context_menu(self):
        action = Mock()
        reasons = QSystemTrayIcon.ActivationReason
        tray_activation(reasons.Trigger, action)
        tray_activation(reasons.DoubleClick, action)
        tray_activation(reasons.Context, action)
        tray_activation(reasons.MiddleClick, action)
        self.assertEqual(action.call_count, 2)

    def test_background_launch_focus_close_and_reopen(self):
        kernel = Mock()
        kernel.WaitForSingleObject.side_effect = [0, 0, 258, 0, 258]
        first, second = Mock(), Mock()
        first.poll.return_value = second.poll.return_value = None
        fallback = Mock()
        with patch.object(native_window, "wake_event", return_value=(kernel, 123)), \
             patch.object(native_window.subprocess, "Popen", side_effect=[first, second]) as start:
            window = native_window.Window("http://127.0.0.1:2345/open/test", fallback)
            window.poll()
            window.poll()
            self.assertEqual(start.call_count, 1)
            self.assertEqual(first.stdin.write.call_args.args, (b"focus\n",))
            first.poll.return_value = 0
            window.poll()
            self.assertIsNone(window.process)
            window.poll()
            window.poll()
            self.assertEqual(start.call_count, 2)
            self.assertIs(window.process, second)
            second.stdin.write.assert_called_once_with(b"http://127.0.0.1:2345/open/test\n")
            fallback.assert_not_called()
            window.close()
            kernel.CloseHandle.assert_called_once_with(123)

    def test_second_client_only_requests_focus(self):
        kernel = Mock()
        with patch.object(native_window, "wake_event", return_value=(kernel, 123)):
            native_window.request_focus()
        kernel.SetEvent.assert_called_once_with(123)
        kernel.CloseHandle.assert_called_once_with(123)


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class UpdateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "app"
        self.target = self.root / "neirocomm.exe"
        self.client = self.root / "versions" / update.VERSION / "neirocomm.exe"
        self.client.parent.mkdir(parents=True)
        self.client.write_bytes(b"active client fixture")
        self.target.write_bytes(b"old launcher")
        self.bundled = self.root / "test-setup.exe"
        self.bundled.write_bytes(b"fresh launcher")
        self.expected = update.digest(self.bundled)
        self.backup = self.root / "neirocomm.launcher.0.4.1.bak"
        self.marker = self.root.parent / "device.bin"
        self.marker.write_bytes(b"unchanged")
        self.record = self.root / "current.txt"
        self.record.write_text("\n".join(["neirocomm/windows-x64/v1", update.VERSION,
            str(self.client.stat().st_size), update.digest(self.client), "fixture"]), encoding="ascii")
        known = patch.dict(update.PREVIOUS, {update.digest(self.target): "0.4.1"}, clear=True)
        known.start()
        self.addCleanup(known.stop)

    def upgrade(self):
        update.upgrade(self.root, self.client, self.bundled, self.expected)

    def test_upgrade_and_another_launch(self):
        self.upgrade()
        self.upgrade()
        self.assertEqual(self.target.read_bytes(), b"fresh launcher")
        self.assertEqual(self.backup.read_bytes(), b"old launcher")
        self.assertEqual(self.marker.read_bytes(), b"unchanged")
        self.assertFalse(list(self.root.glob("*.part")))

    def test_unchanged_for_probe_standalone_or_newer_launcher(self):
        update.upgrade(self.root, self.bundled, self.bundled, self.expected)
        self.assertEqual(self.target.read_bytes(), b"old launcher")
        self.target.write_bytes(b"different installation")
        self.upgrade()
        self.assertEqual(self.target.read_bytes(), b"different installation")
        self.assertFalse(self.backup.exists())

    def test_invalid_bundle_and_inactive_client_are_ignored(self):
        update.upgrade(self.root, self.client, self.bundled, "bad hash")
        self.assertEqual(self.target.read_bytes(), b"old launcher")
        self.client.write_bytes(b"not active")
        self.upgrade()
        self.assertEqual(self.target.read_bytes(), b"old launcher")
        self.assertFalse(self.backup.exists())

    def test_partial_rename_recovers_original(self):
        def fail(target, source, backup):
            target.rename(backup)
            raise PermissionError("Sharing violation")
        with patch.object(update, "replace_with_backup", side_effect=fail):
            with self.assertRaises(PermissionError):
                self.upgrade()
        self.assertEqual(self.target.read_bytes(), b"old launcher")
        self.assertFalse(list(self.root.glob("*.part")))


if __name__ == "__main__":
    unittest.main()
