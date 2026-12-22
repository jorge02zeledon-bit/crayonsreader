"""Raspberry Pi camera via picamera2 / libcamera.

Install on Raspberry Pi OS with:  sudo apt install -y python3-picamera2
This file only imports picamera2 when the backend is actually opened, so the
package still works on machines without a Pi camera.
"""
from __future__ import annotations

import time
from typing import Optional

import numpy as np

from .base import Camera, CameraError


class Picamera2Camera(Camera):
    name = "picamera2"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._cam = None

    def open(self) -> None:
        try:
            from picamera2 import Picamera2  # type: ignore
        except ImportError as exc:
            raise CameraError("picamera2 is not installed (sudo apt install python3-picamera2)") from exc

        try:
            self._cam = Picamera2(camera_num=int(self.settings.camera_num))
        except Exception as exc:  # noqa: BLE001
            found = list_cameras()
            hint = f" (detected: {', '.join(c['label'] for c in found)})" if found else ""
            raise CameraError(f"could not open Pi camera {self.settings.camera_num}: {exc}{hint}") from exc

        s = self.settings
        config = self._cam.create_still_configuration(
            main={"size": (s.width, s.height), "format": "RGB888"},
            lores={"size": (640, 480), "format": "YUV420"},
            buffer_count=2,
        )
        self._cam.configure(config)
        self._cam.start()
        time.sleep(0.5)  # let AE/AWB settle
        self._setup_autofocus()
        if s.exposure_us or s.analogue_gain:
            self.set_manual_exposure(s.exposure_us, s.analogue_gain)
        self._open = True

    @property
    def has_autofocus(self) -> bool:
        return self._cam is not None and "AfMode" in (self._cam.camera_controls or {})

    def _setup_autofocus(self) -> None:
        if not self.has_autofocus:
            return
        from libcamera import controls  # type: ignore

        mode = (self.settings.autofocus or "continuous").lower()
        if mode == "continuous":
            self._cam.set_controls({"AfMode": controls.AfModeEnum.Continuous, "AfSpeed": controls.AfSpeedEnum.Fast})
        elif mode == "cycle":
            self._cam.set_controls({"AfMode": controls.AfModeEnum.Auto})
            self.autofocus_cycle()
        elif mode == "manual":
            self._cam.set_controls({"AfMode": controls.AfModeEnum.Manual, "LensPosition": float(self.settings.lens_position)})
        # "off": leave whatever the driver defaults to

    def autofocus_cycle(self, timeout_s: float = 3.0) -> bool:
        """Run one autofocus sweep and wait for it to finish. Returns True if focus was found."""
        if not self.has_autofocus:
            return False
        try:
            return bool(self._cam.autofocus_cycle(wait=True))
        except Exception:  # noqa: BLE001 - older picamera2 without wait kwarg
            from libcamera import controls  # type: ignore

            self._cam.set_controls({"AfMode": controls.AfModeEnum.Auto, "AfTrigger": controls.AfTriggerEnum.Start})
            t0 = time.monotonic()
            while time.monotonic() - t0 < timeout_s:
                md = self._cam.capture_metadata()
                if md.get("AfState") in (2, 3):  # Focused / Failed
                    return md.get("AfState") == 2
            return False

    def close(self) -> None:
        if self._cam is not None:
            try:
                self._cam.stop()
                self._cam.close()
            finally:
                self._cam = None
        self._open = False

    def set_manual_exposure(self, exposure_us: Optional[int], analogue_gain: Optional[float]) -> None:
        super().set_manual_exposure(exposure_us, analogue_gain)
        if self._cam is None:
            return
        if exposure_us is None and analogue_gain is None:
            self._cam.set_controls({"AeEnable": True, "AwbEnable": True})
            return
        controls = {"AeEnable": False}
        if exposure_us is not None:
            controls["ExposureTime"] = int(exposure_us)
        if analogue_gain is not None:
            controls["AnalogueGain"] = float(analogue_gain)
        self._cam.set_controls(controls)
        # Long exposures need a frame or two before the new settings apply.
        time.sleep(min(2.0, 2 * (exposure_us or 0) / 1e6 + 0.2))

    def capture(self) -> np.ndarray:
        if self._cam is None:
            raise CameraError("camera not open")
        if (self.settings.autofocus or "").lower() == "cycle":
            self.autofocus_cycle()
        frame = self._cam.capture_array("main")
        # picamera2 RGB888 is actually BGR byte order in memory for OpenCV compatibility.
        frame = frame[:, :, ::-1].copy()
        return self._apply_rotation(frame)

    def preview(self) -> np.ndarray:
        """Preview from the main stream, downscaled, so its colours always match the captured pages.

        The lores YUV420 path showed swapped red/blue on the Pi 5 (a blue book previewed orange).
        """
        if self._cam is None:
            raise CameraError("camera not open")
        import cv2

        frame = self._cam.capture_array("main")
        # picamera2 RGB888 is BGR byte order in memory; flip to RGB like capture() does.
        rgb = frame[:, :, ::-1]
        h, w = rgb.shape[:2]
        if w > 640:
            rgb = cv2.resize(rgb, (640, max(1, int(h * 640 / w))), interpolation=cv2.INTER_AREA)
        return self._apply_rotation(np.ascontiguousarray(rgb))

    def metadata(self) -> dict:
        if self._cam is None:
            return {}
        return dict(self._cam.capture_metadata())

    def sensor_info(self) -> dict:
        if self._cam is None:
            return {}
        props = dict(getattr(self._cam, "camera_properties", {}) or {})
        out = {k: props[k] for k in ("Model", "PixelArraySize", "UnitCellSize", "Location") if k in props}
        out["autofocus"] = self.has_autofocus
        return out


def list_cameras() -> list:
    """Cameras libcamera can see, in the order picamera2 numbers them."""
    try:
        from picamera2 import Picamera2  # type: ignore
    except ImportError:
        return []
    out = []
    for i, info in enumerate(Picamera2.global_camera_info()):
        out.append({
            "num": info.get("Num", i),
            "model": info.get("Model"),
            "id": info.get("Id"),
            "location": info.get("Location"),
            "label": f"{info.get('Num', i)}: {info.get('Model')} ({info.get('Id')})",
        })
    return out
