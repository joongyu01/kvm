"""Hardware-free tests for the shared DirectShow selector and CLI output."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from cv2_enumerate_cameras import CameraInfo

import kvm_cli as cli
import kvm_viewer as viewer


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "KVM_CAM_NAME": "USB Video", "KVM_EXACT_PATH": "0",
        }))
        self.open = self.enterContext(patch.object(cv2, "VideoCapture"))
        self.devices = self.enterContext(patch.object(viewer, "cameras"))
        self.hdmi = CameraInfo(0, "USB Video", "hdmi", 0x345F, 0x2109, cv2.CAP_DSHOW)
        self.webcam = CameraInfo(1, "Integrated Camera", "other", 1, 2, cv2.CAP_DSHOW)
        self.devices.return_value = [self.hdmi, self.webcam]

    def test_device_order_and_stale_index(self):
        with self.assertRaises(SystemExit):
            viewer.open_capture(1920, 1080, index="1")
        self.open.assert_not_called()
        viewer.open_capture(1920, 1080)
        self.assertEqual(self.open.call_args.args[:2], (0, cv2.CAP_DSHOW))

    def test_missing_duplicate_and_wrong_usb_id(self):
        other = CameraInfo(1, "USB Video", "other", 0, 0, cv2.CAP_DSHOW)
        for devices in ([], [self.webcam], [self.hdmi, self.hdmi], [other]):
            self.devices.return_value = devices
            with self.assertRaises(SystemExit):
                viewer.open_capture(1920, 1080)
        self.open.assert_not_called()

    def test_disconnect_during_open(self):
        self.devices.side_effect = [[self.hdmi], [self.webcam]]
        with self.assertRaises(SystemExit):
            viewer.open_capture(1920, 1080)
        self.open.return_value.read.assert_not_called()
        self.open.return_value.release.assert_called_once()

    def test_saved_paths(self):
        image = np.zeros((8, 8, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli, "grab", return_value=image):
            base = Path(tmp) / "화면.png"
            with redirect_stdout(io.StringIO()) as output:
                cli.main(["shot", str(base), "crop", str(base), "0", "0", "2", "2"])
            paths = [Path(line.removeprefix("saved ")) for line in output.getvalue().splitlines()]
            self.assertEqual(len(set(paths)), 2)
            self.assertFalse(base.exists())
            for path, size in zip(paths, [8, 4]):
                img = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
                self.assertEqual(img.shape[:2], (size, size))
            with patch.dict(os.environ, KVM_EXACT_PATH="1"), redirect_stdout(io.StringIO()):
                cli.main(["shot", str(base)])
            self.assertTrue(base.exists())
