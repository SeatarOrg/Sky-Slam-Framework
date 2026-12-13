import ast
import hashlib
import os
import sys
import tempfile
from urllib.request import urlopen
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort


MODEL_URL = 'https://github.com/24570142158/Sky-yolo-models/releases/download/v1.0.0/sky.onnx'
MODEL_SHA256 = '9277f27fc17fa0ca4284190e0e03027b1f73a5a72de0b5b971675ab0f2063a56'


def model_path(model_name='sky.onnx'):
    path = Path(__file__).resolve().with_name(model_name)
    if path.is_file() or model_name != 'sky.onnx':
        return path
    print(f'正在下载模型 {MODEL_URL}', file=sys.stderr, flush=True)
    try:
        with urlopen(MODEL_URL, timeout=30) as response:
            data = response.read(5_243_973 + 1)
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise ValueError('模型 SHA-256 校验失败')
        # Publish a complete file without overwriting a concurrent download or user model.
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            staged = Path(temp) / path.name
            staged.write_bytes(data)
            try:
                os.link(staged, path)
            except FileExistsError:
                if not path.is_file():
                    raise
    except (OSError, ValueError) as exc:
        raise RuntimeError(f'{exc}。请手动下载 {MODEL_URL} 并放到 {path}') from exc
    return path


def prepare(image, width, height):
    h, w = image.shape[:2]
    scale = min(width / w, height / h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    left, top = (width - nw) // 2, (height - nh) // 2
    inner = image if (nw, nh) == (w, h) else cv2.resize(image, (nw, nh))
    padded = cv2.copyMakeBorder(inner, top, height - nh - top, left,
                                width - nw - left, cv2.BORDER_CONSTANT, value=(114, 114, 114))
    return cv2.dnn.blobFromImage(padded, 1 / 255.0, swapRB=True), (left, top, nw / w, nh / h)


def decode(raw, names, transform, shape, conf, iou):
    rows = raw[0].T
    if rows.shape[1] != 4 + len(names):
        raise ValueError(f'Unexpected detection shape: {raw.shape}')
    scores = raw[0, 4:].max(axis=0)
    keep = scores > conf
    if not keep.any():
        return []
    classes = rows[keep, 4:].argmax(axis=1)
    boxes, scores = rows[keep, :4].copy(), scores[keep]
    boxes[:, :2] -= boxes[:, 2:] / 2  # center xywh -> top-left xywh for NMS
    left, top, sx, sy = transform
    h, w = shape[:2]
    result = []
    for cls in np.unique(classes):
        group = np.flatnonzero(classes == cls)
        chosen = cv2.dnn.NMSBoxes(boxes[group].tolist(), scores[group].tolist(), conf, iou)
        for idx in np.asarray(chosen, dtype=int).ravel():
            j = group[idx]
            x, y, bw, bh = boxes[j]
            x1, x2 = np.clip([(x-left)/sx, (x+bw-left)/sx], 0, w)
            y1, y2 = np.clip([(y-top)/sy, (y+bh-top)/sy], 0, h)
            if x2 > x1 and y2 > y1:
                result.append(dict(class_id=int(cls), label=names[int(cls)], score=float(scores[j]),
                                   xyxy=list(map(float, (x1, y1, x2, y2)))))
    return sorted(result, key=lambda d: -d['score'])


class Detector:
    def __init__(self, threads=0, model_name='sky.onnx'):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(model_path(model_name)), opts,
                                            providers=['CPUExecutionProvider'])
        self.inp = self.session.get_inputs()[0]
        self.input_shape = tuple(self.inp.shape)
        self.names = ast.literal_eval(self.session.get_modelmeta().custom_metadata_map['names'])

    def infer(self, blob):
        return self.session.run(None, {self.inp.name: blob})[0]

    def predict(self, image, conf=0.25, iou=0.50):
        _, _, height, width = self.input_shape
        h, w = image.shape[:2]
        if w == width and h <= height:
            # The 720p live path never resizes at this step. Reuse this lane's FP32
            # tensor and normalize only actual image pixels, not the letterbox bars.
            key = (h, width, height)
            if getattr(self, '_blob_key', None) != key:
                self._blob = np.full((1, 3, height, width), np.float32(114)*np.float32(1/255), np.float32)
                self._blob_key = key
            top = (height-h)//2
            blob, transform = self._blob, (0, top, 1., 1.)
            for c in range(3):
                np.multiply(image[:, :, 2-c], np.float32(1/255), out=blob[0, c, top:top+h])
        else:
            blob, transform = prepare(image, width, height)
        raw = self.infer(blob)
        return decode(raw, self.names, transform, image.shape, conf, iou)


class OpenVINODetector(Detector):
    """One synchronous request per device; no conversion on disk or quantization."""
    def __init__(self, threads=8, model_name='sky.onnx'):
        import openvino as ov
        core = ov.Core()
        graph = core.read_model(str(model_path(model_name)))
        self.names = ast.literal_eval(graph.get_rt_info(['framework', 'names']).value)
        config = {'PERFORMANCE_HINT': 'LATENCY', 'NUM_STREAMS': '1', 'INFERENCE_PRECISION_HINT': 'f32'}
        if threads:
            config['INFERENCE_NUM_THREADS'] = str(threads)
        self.compiled = core.compile_model(graph, 'CPU', config)
        self.input_shape = tuple(self.compiled.input().shape)
        self.request = self.compiled.create_infer_request()

    def infer(self, blob):
        # The output view is consumed by decode before this request is reused.
        return self.request.infer({0: blob}, share_inputs=True, share_outputs=True)[self.compiled.output()]


class DirectMLDetector(Detector):
    def __init__(self, model_name, device):
        if __package__:
            from .dxgi import adapters
        else:
            from dxgi import adapters
        available = adapters()
        if not available or 'DmlExecutionProvider' not in ort.get_available_providers():
            raise RuntimeError('未发现硬件适配器或 DirectML 执行提供程序')
        if device == 'auto':
            index = next((i for i, (_, vendor) in available.items() if vendor == 0x10de), None)
            if index is None:
                raise RuntimeError(f'未找到 NVIDIA 独显，可用适配器为 {available}')
        else:
            index = int(device)
        if index not in available:
            raise ValueError(f'无 GPU {index}，可用: {available}')
        self.device_name = f'DirectML {index}: {available[index][0]}'
        opts = ort.SessionOptions()
        opts.enable_mem_pattern = False
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(model_path(model_name)), opts,
                                            providers=[('DmlExecutionProvider', {'device_id': index})])
        if self.session.get_providers()[0] != 'DmlExecutionProvider':
            raise RuntimeError('DirectML 初始化失败，已停止推理')
        self.session.disable_fallback()
        self.inp = self.session.get_inputs()[0]
        self.input_shape = tuple(self.inp.shape)
        self.names = ast.literal_eval(self.session.get_modelmeta().custom_metadata_map['names'])
