"""Collect low-overhead live pipeline timings and write a self-contained report."""
import csv
from datetime import datetime
import html
import json
import math
from pathlib import Path
import statistics
import time
from collections import defaultdict

from tests import hloc_stability


class PerformanceRecorder:
    """Record HLoc/YOLO result events after the selected components are ready."""

    WORKERS = ("hloc", "yolo")
    REQUIRED_READY = ("hloc", "yolo", "map")
    FIELDS = (
        "kind", "sequence", "capture_monotonic_s", "processed_monotonic_s",
        "received_monotonic_s", "compute_ms", "end_to_end_ms", "sequence_gap",
        "nonempty_result", "over_500ms", "has_player_position",
    )

    def __init__(self, output_root, duration, *, map_name, reference, warmup_timeout=300,
                 workers=WORKERS, map_viewer=True, yolo_fps=10, source="窗口", test=None,
                 yolo_overlay=False):
        self.workers = tuple(workers)
        if not self.workers or not set(self.workers).issubset(self.WORKERS):
            raise ValueError("Expected hloc and/or yolo")
        self.required_ready = self.workers + (("map",) if map_viewer else ())
        self.yolo_fps = yolo_fps if "yolo" in self.workers else None
        self.yolo_overlay = yolo_overlay
        self.source = source
        self.test = test
        self.duration = float(duration)
        self.warmup_timeout = float(warmup_timeout)
        if not math.isfinite(self.duration) or self.duration <= 0:
            raise ValueError("duration must be a positive finite number")
        if not math.isfinite(self.warmup_timeout) or self.warmup_timeout <= 0:
            raise ValueError("warmup_timeout must be a positive finite number")
        self.created_at = time.monotonic()
        self.map_name = str(map_name)
        self.reference = str(reference)
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        root = Path(output_root)
        root.mkdir(parents=True, exist_ok=True)
        self.run_dir = root / stamp
        self.run_dir.mkdir()
        self.csv_path = self.run_dir / "frames.csv"
        self.summary_path = self.run_dir / "summary.json"
        self.html_path = self.run_dir / "report.html"
        self._stream = self.csv_path.open("w", newline="", encoding="utf-8")
        self.tracking_path = self.run_dir / 'hloc.tracking.jsonl'
        self._tracking = None
        self.mouse = None
        self.mouse_status = 'disabled'
        self._writer = csv.DictWriter(self._stream, fieldnames=self.FIELDS)
        self._writer.writeheader()
        self._stream.flush()
        self._last_flush = time.monotonic()
        self._ready = set()
        self.started_at = None
        self.finished = False
        self.last_sequence = {}
        self.samples = {kind: {"compute_ms": [], "end_to_end_ms": []} for kind in self.workers}
        self.frame_counts = defaultdict(int)
        self.nonempty_counts = defaultdict(int)
        self.skipped_counts = defaultdict(int)
        self.devices = {}
        self.stale_counts = defaultdict(int)
        self.position_count = 0
        self.fresh_position_count = 0
        self.last_fresh_position = None
        self.max_position_gap = 0.0

    def mark_loaded(self, kind, device):
        if kind in self.workers:
            self.devices[kind] = str(device)

    def mark_ready(self, kind):
        if self.finished or self.warmup_timed_out or kind not in self.required_ready:
            return False
        self._ready.add(kind)
        if self.started_at is None and all(worker in self._ready for worker in self.required_ready):
            self.started_at = time.monotonic()
            return True
        return False

    @property
    def elapsed(self):
        if self.started_at is None:
            return 0.0
        return min(self.duration, max(0.0, time.monotonic() - self.started_at))

    @property
    def warmup_timed_out(self):
        return self.started_at is None and time.monotonic() - self.created_at >= self.warmup_timeout

    @property
    def expired(self):
        return self.warmup_timed_out or (self.started_at is not None and time.monotonic() - self.started_at >= self.duration)

    def record(self, kind, event):
        if self.finished or kind not in self.workers or self.started_at is None:
            return
        received = time.monotonic()
        processed = event.get("processed_at")
        captured = event.get("timestamp")
        sequence = event.get("sequence")
        compute_ms = event.get("processing_ms")
        if any(type(value) not in (int, float) or not math.isfinite(value)
               for value in (processed, captured, compute_ms)):
            return
        if (type(sequence) is not int or sequence <= self.last_sequence.get(kind, 0)
                or compute_ms < 0 or not self.started_at <= captured <= processed <= received
                or received >= self.started_at + self.duration):
            return
        latency_ms = (received - captured) * 1000
        stale = latency_ms > 500
        previous = self.last_sequence.get(kind)
        gap = max(0, sequence - previous - 1) if previous is not None else 0
        self.last_sequence[kind] = sequence
        result = event.get("result")
        nonempty = result is not None and (not hasattr(result, "__len__") or len(result) > 0)
        position = result.get("position") if kind == "hloc" and isinstance(result, dict) else None
        has_position = (isinstance(position, (list, tuple)) and len(position) == 3
                        and all(type(v) in (int, float) and math.isfinite(v) for v in position))
        row = {
            "kind": kind,
            "sequence": sequence,
            "capture_monotonic_s": f"{captured:.6f}",
            "processed_monotonic_s": f"{processed:.6f}",
            "received_monotonic_s": f"{received:.6f}",
            "compute_ms": f"{compute_ms:.3f}",
            "end_to_end_ms": f"{latency_ms:.3f}",
            "sequence_gap": gap,
            "nonempty_result": int(nonempty),
            "over_500ms": int(stale),
            "has_player_position": int(has_position) if kind == "hloc" else "",
        }
        self._writer.writerow(row)
        if kind == 'hloc' and 'tracking' in event:
            if self._tracking is None:
                self._tracking = self.tracking_path.open('x', encoding='utf-8')
            sample = dict(event['tracking'], frame=sequence, captured=captured, received=received,
                          has_position=has_position, fresh=has_position and not stale,
                          position_source=result.get('position_source') if isinstance(result, dict) else None)
            sample['mouse'] = (self.mouse.sample(captured) if self.mouse is not None
                               else dict(status=self.mouse_status))
            self._tracking.write(json.dumps(sample, allow_nan=False, separators=(',', ':')) + '\n')
        if received - self._last_flush >= 1.0:
            self._stream.flush()
            if self._tracking is not None:
                self._tracking.flush()
            self._last_flush = received
        self.frame_counts[kind] += 1
        self.nonempty_counts[kind] += int(nonempty)
        self.skipped_counts[kind] += gap
        self.stale_counts[kind] += int(stale)
        if has_position:
            self.position_count += 1
            if not stale:
                self.fresh_position_count += 1
                previous_time = self.last_fresh_position if self.last_fresh_position is not None else self.started_at
                self.max_position_gap = max(self.max_position_gap, received - previous_time)
                self.last_fresh_position = received
        self.samples[kind]["compute_ms"].append(compute_ms)
        self.samples[kind]["end_to_end_ms"].append(latency_ms)

    @staticmethod
    def _distribution(values):
        if not values:
            return {"mean": None, "p50": None, "p95": None, "p99": None, "max": None}
        ordered = sorted(values)

        def percentile(p):
            return ordered[max(0, math.ceil(p * len(ordered)) - 1)]

        return {
            "mean": statistics.fmean(ordered),
            "p50": percentile(0.50),
            "p95": percentile(0.95),
            "p99": percentile(0.99),
            "max": ordered[-1],
        }

    def _build_summary(self, status):
        seconds = self.elapsed
        workers = {}
        for kind in self.workers:
            count = self.frame_counts[kind]
            workers[kind] = {
                "device": self.devices.get(kind),
                "processed_frames": count,
                "result_frames_per_second": count / seconds if seconds > 0 else None,
                "nonempty_results": self.nonempty_counts[kind],
                "nonempty_result_rate": self.nonempty_counts[kind] / count if count else None,
                "over_500ms": self.stale_counts[kind],
                "skipped_sequence_frames": self.skipped_counts[kind],
                "compute_ms": self._distribution(self.samples[kind]["compute_ms"]),
                "end_to_end_ms": self._distribution(self.samples[kind]["end_to_end_ms"]),
            }
        if "hloc" in workers:
            # Include both ends of the measurement, including a run with no positions.
            last_offset = self.last_fresh_position - self.started_at if self.last_fresh_position is not None else 0
            workers["hloc"].update({
                "player_positions": self.position_count,
                "fresh_player_positions": self.fresh_position_count,
                "max_fresh_position_gap_seconds": max(self.max_position_gap, seconds - last_offset) if seconds else None,
            })
        return {
            "status": status,
            "test": self.test,
            "source": self.source,
            "map_viewer": "map" in self.required_ready,
            "yolo_overlay": self.yolo_overlay,
            "yolo_fps": self.yolo_fps,
            "map": self.map_name,
            "reference": self.reference,
            "requested_seconds": self.duration,
            "warmup_timeout_seconds": self.warmup_timeout,
            "warmup_timed_out": self.warmup_timed_out,
            "measured_seconds": seconds,
            "warmup_complete": self.started_at is not None,
            "workers": workers,
            "files": {"frames_csv": self.csv_path.name, "report_html": self.html_path.name},
        }

    def finish(self, status="partial"):
        if self.finished:
            return self.summary_path
        if self.mouse is not None:
            try:
                self.mouse.close()
            except Exception as error:
                print(f'[benchmark] 关闭鼠标诊断时出错。{error}', flush=True)
            self.mouse = None
        summary = self._build_summary(status)
        try:
            self._stream.close()
        finally:
            if self._tracking is not None:
                self._tracking.close()
        if self._tracking is not None:
            summary['workers']['hloc']['stability'] = hloc_stability.analyze(self.tracking_path, self._distribution)
            summary['files'].update(tracking=self.tracking_path.name, requests='hloc.requests.csv',
                                    losses='hloc.losses.csv', motion='hloc.motion.csv')
        self.summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.html_path.write_text(self._render_html(summary), encoding="utf-8")
        self.finished = True
        return self.summary_path

    def _render_html(self, summary):
        rows = []
        for kind, metrics in summary["workers"].items():
            compute = metrics["compute_ms"]
            latency = metrics["end_to_end_ms"]

            def show(value, precision=1):
                return "—" if value is None else f"{value:.{precision}f}"

            def distribution(values):
                return " / ".join(show(values[key]) for key in ("mean", "p50", "p95", "p99", "max"))
            rows.append(
                "<tr>"
                f"<th>{html.escape(kind.upper())}</th>"
                f"<td>{html.escape(metrics['device'] or 'unknown')}</td>"
                f"<td>{metrics['processed_frames']}</td>"
                f"<td>{show(metrics['result_frames_per_second'], 2)}</td>"
                f"<td>{distribution(compute)}</td>"
                f"<td>{distribution(latency)}</td>"
                f"<td>{metrics['over_500ms']}</td>"
                f"<td>{show(metrics['nonempty_result_rate'], 3)}</td>"
                f"<td>{metrics['skipped_sequence_frames']}</td>"
                "</tr>"
            )
        hloc = summary["workers"].get("hloc")
        position_info = (f"<p>HLoc 有玩家坐标 {hloc['player_positions']} 帧，其中延迟不超过 500 ms 的有 {hloc['fresh_player_positions']} 帧。最长未收到新鲜坐标的间隔（含首尾）为 {show(hloc['max_fresh_position_gap_seconds'], 3)} 秒。</p>\n"
                         if hloc else "")
        settings = f"来源：{html.escape(self.source)}　点云显示：{'开' if summary['map_viewer'] else '关'}"
        if self.yolo_fps is not None:
            settings += f"　YOLO 限帧：{self.yolo_fps} FPS"
            settings += f"　检测叠加层：{'启用' if self.yolo_overlay else '关闭'}"
        return """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Sky 性能测试报告</title>
<style>body{font:15px system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#172033}table{border-collapse:collapse;width:100%;margin:1rem 0}th,td{border:1px solid #cbd5e1;padding:.55rem;text-align:left}thead,th{background:#f1f5f9}code{background:#f1f5f9;padding:.15rem .3rem}</style>
<h1>Sky 性能测试报告</h1>
<p>状态：<b>""" + html.escape(summary["status"]) + "</b>　地图：<b>" + html.escape(summary["map"]) + "</b></p>\n" + \
            f"<p>{settings}</p><p>预热完成后测量 {summary['measured_seconds']:.1f}s（目标 {summary['requested_seconds']:.1f}s）。采集到结果的延迟包含工作进程与主进程事件传递。</p>\n" + \
            "<table><thead><tr><th>工作进程</th><th>设备</th><th>帧数</th><th>FPS</th><th>处理耗时 ms（均值 / P50 / P95 / P99 / 最大）</th><th>端到端延迟 ms（均值 / P50 / P95 / P99 / 最大）</th><th>超过 500 ms</th><th>非空比例</th><th>帧序号跳跃</th></tr></thead><tbody>" + \
            "".join(rows) + "</tbody></table>\n" + \
            position_info + hloc_stability.render(hloc.get('stability') if hloc else None) + \
            f"<p>逐帧数据：<a href=\"{html.escape(self.csv_path.name)}\">frames.csv</a>　摘要：<a href=\"{html.escape(self.summary_path.name)}\">summary.json</a></p>\n" + \
            "<p>HLoc 非空结果可能只有相机信息。YOLO 非空表示检测到目标。FPS 只统计在测量期内采集并收到的结果，包含空结果。序号跳跃包含主动跳帧。报告不包含 GPU 利用率、温度或显存指标。</p></html>\n"
