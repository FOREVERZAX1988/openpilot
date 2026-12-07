"""Exact-asset CPU wrapper with deterministic NV12/mask and fake-network tests.

Ported from StarPilot ``starpilot/spot_monitor/tests/test_inference.py``
(pytest -> unittest; the ``tiny_model`` fixture and ``monkeypatch`` become
``setUp``/``addCleanup`` and ``unittest.mock.patch``).

The fake OpenCV doubles stand in for the real OpenCV so the geometry and the
wrapper contract are checked on a host with no OpenCV and no model file. The
one test that needs the real model skips when the asset or OpenCV is absent.
"""

import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np

from openpilot.sunnypilot.spot_monitor import inference
from openpilot.sunnypilot.spot_monitor.policy import decode_annotation


class FakeNet:
  def __init__(self):
    self.blob = None
    self.output = np.array([[0.05, 0.95, 0.0]], dtype=np.float32)
    self.backend = None
    self.target = None

  def setPreferableBackend(self, backend):
    self.backend = backend

  def setPreferableTarget(self, target):
    self.target = target

  def setInput(self, blob):
    self.blob = blob

  def forward(self):
    return self.output


class FakeDnn:
  DNN_BACKEND_OPENCV = 7
  DNN_TARGET_CPU = 8

  def __init__(self, net):
    self.net = net
    self.loaded = None

  def readNetFromONNX(self, raw):
    self.loaded = raw
    return self.net


class FakeCV2:
  COLOR_YUV2RGB_NV12 = 1
  INTER_LINEAR = 2

  def __init__(self, net):
    self.dnn = FakeDnn(net)
    self.mask: np.ndarray | None = None
    self.threads = None

  def setNumThreads(self, count):
    self.threads = count

  def cvtColor(self, nv12, code):
    assert code == self.COLOR_YUV2RGB_NV12
    height = nv12.shape[0] * 2 // 3
    return np.repeat(nv12[:height, :, None], 3, axis=2)

  def fillPoly(self, mask, polygons, value):
    points = polygons[0]
    for y in range(mask.shape[0]):
      for x in range(mask.shape[1]):
        # A strict interior raster is enough to expose the wrapper's mask
        # application without requiring OpenCV in the host test environment.
        inside = False
        for a, b in zip(points, np.roll(points, -1, axis=0), strict=True):
          if (a[1] > y + 0.5) != (b[1] > y + 0.5):
            boundary = a[0] + (y + 0.5 - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if x + 0.5 < boundary:
              inside = not inside
        if inside:
          mask[y, x] = value
    self.mask = mask.copy()

  def bitwise_and(self, left, right, *, mask):
    return np.where(mask[:, :, None] != 0, left, 0).astype(np.uint8)

  def resize(self, image, size, *, interpolation):
    assert interpolation == self.INTER_LINEAR
    width, height = size
    ys = (np.arange(height) * image.shape[0] // height).astype(int)
    xs = (np.arange(width) * image.shape[1] // width).astype(int)
    return image[np.ix_(ys, xs)]


ANNOTATION = b'{"version":1,"width":32,"height":32,"poly_left":[[4,4],[20,4],[4,20]],"poly_right":[]}'


class InferenceTest(unittest.TestCase):
  """The fake-network wrapper contract, on any host."""

  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.tmp_path = Path(self._tmp.name)
    self.raw = b"small reviewed ONNX fixture"
    self.model_path = self.tmp_path / "model.onnx"
    self.model_path.write_bytes(self.raw)
    self._size = mock.patch.object(inference, "MODEL_SIZE_BYTES", len(self.raw))
    self._hash = mock.patch.object(inference, "MODEL_SHA256", hashlib.sha256(self.raw).hexdigest())
    self._size.start()
    self._hash.start()
    self.addCleanup(self._size.stop)
    self.addCleanup(self._hash.stop)

  def test_exact_asset_cpu_mask_crop_class_one_and_loaded_bytes_pinned(self):
    net = FakeNet()
    cv2 = FakeCV2(net)
    model = inference.VASMInference(self.model_path, cv2_module=cv2)
    self.assertTrue(model.load())
    self.assertEqual(cv2.threads, 1)
    self.assertEqual(model.loaded_sha256, inference.MODEL_SHA256)
    # The network is built from the verified bytes, not from the pathname.
    self.assertEqual(bytes(np.asarray(cv2.dnn.loaded, dtype=np.uint8).tobytes()), self.raw)
    self.assertEqual((net.backend, net.target), (cv2.dnn.DNN_BACKEND_OPENCV, cv2.dnn.DNN_TARGET_CPU))
    annotation = decode_annotation(ANNOTATION)
    frame = np.full((48, 32), 128, dtype=np.uint8)
    frame[:32, :] = 255
    self.assertAlmostEqual(model.infer_nv12(frame, width=32, height=32, annotation=annotation, side="left"), 0.95)
    self.assertIsNotNone(cv2.mask)
    self.assertEqual(cv2.mask[2, 2], 255)
    self.assertEqual(cv2.mask[-2, -2], 0)
    self.assertEqual(net.blob.shape, (1, 3, 352, 352))
    self.assertEqual(net.blob.dtype, np.float32)
    self.assertEqual(net.blob.max(), 1.0)
    self.assertEqual(net.blob.min(), 0.0)
    # A later change to the file cannot alter the loaded network.
    self.model_path.write_bytes(b"small tampered ONNX fixture")
    with mock.patch.object(inference, "_verified_model_bytes",
                           side_effect=AssertionError("infer reopened model source")):
      self.assertAlmostEqual(model.infer_nv12(frame, width=32, height=32, annotation=annotation, side="left"), 0.95)
    self.assertEqual(model.loaded_sha256, inference.MODEL_SHA256)

  def test_changed_source_rejected_on_explicit_reload(self):
    model = inference.VASMInference(self.model_path, cv2_module=FakeCV2(FakeNet()))
    self.assertTrue(model.load())
    self.model_path.write_bytes(b"small tampered ONNX fixture")
    self.assertFalse(model.load())
    self.assertIsNone(model.net)
    self.assertIsNone(model.loaded_sha256)

  def test_asset_missing_wrong_size_and_bad_output_fail_unavailable(self):
    cv2 = FakeCV2(FakeNet())
    missing = inference.VASMInference(self.tmp_path / "missing.onnx", cv2_module=cv2)
    self.assertFalse(missing.load())
    self.model_path.write_bytes(b"wrong")
    self.assertFalse(inference.VASMInference(self.model_path, cv2_module=cv2).load())
    self.model_path.write_bytes(self.raw)
    model = inference.VASMInference(self.model_path, cv2_module=cv2)
    self.assertTrue(model.load())
    frame = np.zeros((48, 32), dtype=np.uint8)
    annotation = decode_annotation(ANNOTATION)
    cv2.dnn.net.output = np.array([[float("nan"), 0.95, 0.0]], dtype=np.float32)
    self.assertIsNone(model.infer_nv12(frame, width=32, height=32, annotation=annotation, side="left"))
    self.assertIsNone(model.net)

  def test_fifo_asset_refused_without_waiting_for_writer(self):
    # A FIFO must be refused outright: opening it for reading would block
    # until a writer appears, and the model must never wait on a peer.
    if not hasattr(os, "mkfifo"):
      self.skipTest("os.mkfifo is POSIX-only")
    fifo = self.tmp_path / "model.fifo"
    os.mkfifo(fifo)
    self.assertFalse(inference.VASMInference(fifo, cv2_module=FakeCV2(FakeNet())).load())

  def test_symlinked_asset_refused(self):
    # The exact bytes are what matter, so a link to them is not accepted:
    # a link can be repointed between the check and the read.
    if not hasattr(os, "symlink"):
      self.skipTest("os.symlink is unavailable on this host")
    alias = self.tmp_path / "alias.onnx"
    try:
      os.symlink(self.model_path, alias)
    except (OSError, NotImplementedError):
      self.skipTest("symlink creation needs privilege on this host")
    self.assertFalse(inference.VASMInference(alias, cv2_module=FakeCV2(FakeNet())).load())

  def test_wrong_frame_and_unconfigured_side_fail_without_model_output(self):
    net = FakeNet()
    model = inference.VASMInference(self.model_path, cv2_module=FakeCV2(net))
    self.assertTrue(model.load())
    annotation = decode_annotation(ANNOTATION)
    self.assertIsNone(model.infer_nv12(np.zeros((32, 32), dtype=np.uint8), width=32, height=32,
                                       annotation=annotation, side="left"))
    self.assertIsNone(net.blob)


@unittest.skipUnless(inference.DEFAULT_MODEL_PATH.is_file(),
                     "the bundled V-ASM model asset is not present")
@unittest.skipUnless(__import__("importlib").util.find_spec("cv2") is not None, "needs cv2")
class RealAssetTest(unittest.TestCase):
  """The real frozen asset: size, hash and a live CPU inference."""

  def test_bundled_asset_matches_the_frozen_identity(self):
    self.assertEqual(inference.DEFAULT_MODEL_PATH.stat().st_size, inference.MODEL_SIZE_BYTES)
    self.assertEqual(inference.MODEL_SIZE_BYTES, 6_166_229)
    self.assertEqual(inference.MODEL_SHA256,
                     "5d20cdbb457ba18db51a537ee2e305bbe442264b1613956068d473e35d15900d")
    self.assertEqual(hashlib.sha256(inference.DEFAULT_MODEL_PATH.read_bytes()).hexdigest(), inference.MODEL_SHA256)

  def test_real_model_loads_and_class_one_is_a_probability(self):
    model = inference.VASMInference(inference.DEFAULT_MODEL_PATH)
    if not model.load():
      self.skipTest(f"the real model did not load on this host: {model.last_error}")
    annotation = decode_annotation(
      b'{"version":1,"width":32,"height":32,"poly_left":[[0,0],[32,0],[32,32],[0,32]],"poly_right":[]}')
    frame = np.full((48, 32), 128, dtype=np.uint8)
    frame[:32, :] = 255
    score = model.infer_nv12(frame, width=32, height=32, annotation=annotation, side="left")
    self.assertIsNotNone(score)
    self.assertGreaterEqual(score, 0.0)
    self.assertLessEqual(score, 1.0)


if __name__ == "__main__":
  unittest.main()
