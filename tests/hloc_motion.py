"""Align measured motion, live point attrition and asynchronous matches by source frame."""
from collections import Counter, defaultdict
import csv
import json
import math


FIELDS = (
    'frame', 'sequence', 'captured', 'dt_ms', 'mouse_status', 'mouse_events', 'mouse_dx', 'mouse_dy',
    'mouse_path', 'mouse_path_100ms', 'mouse_counts_s', 'turn_deg', 'turn_deg_s', 'yaw_deg', 'pitch_deg',
    'live_reason', 'input_points', 'forward_points', 'backward_points', 'inliers', 'lost_points',
    'lost_points_s', 'active_points', 'takeover_id', 'request_id', 'purpose', 'search', 'local_fallback', 'match_status',
    'match_ms', 'outcome', 'elapsed_ms', 'input_path_100ms', 'lifetime_ms', 'lead_ms',
    'signal', 'busy', 'early', 'added_points',
)
METRICS = {
    'mouse_path': '鼠标路径长度（count / 帧）', 'mouse_counts_s': '鼠标速度（count / 秒）',
    'turn_deg': '相邻姿态转角（°）', 'turn_deg_s': '转动速度（° / 秒）',
    'lost_points': '实时跟踪流失（点 / 帧）', 'lost_points_s': '实时跟踪流失（点 / 秒）',
    'match_ms': '地图匹配返回（ms）', 'refresh_ms': '刷新成功接管（ms）',
}


def angles(previous, current):
    # Rows are the camera axes in world coordinates. Express the new optical
    # axis in the previous camera frame (right, down, forward).
    def dot(a, b):
        return sum(x * y for x, y in zip(a, b))

    trace = sum(dot(a, b) for a, b in zip(previous, current))
    turn = math.degrees(math.acos(max(-1., min(1., (trace - 1) / 2))))
    x, y, z = (dot(axis, current[2]) for axis in previous)
    return turn, math.degrees(math.atan2(x, z)), math.degrees(math.atan2(-y, math.hypot(x, z)))


def measure(previous, frame, requests):
    row = {key: frame[key] for key in ('frame', 'sequence', 'captured', 'active_points')}
    mouse = frame.get('mouse', {'status': 'disabled'})
    row.update({'mouse_' + k: v for k, v in mouse.items()})
    row.update(frame.get('forecast') or {})
    dt = frame['captured'] - previous['captured'] if previous else 0.
    adjacent = previous and frame['sequence'] == previous['sequence'] + 1
    if dt > 0:
        row['dt_ms'] = round(dt * 1000, 3)
        if mouse['status'] == 'ok':
            row['mouse_counts_s'] = round(mouse['path'] / dt, 3)
    if adjacent and previous.get('cam_from_world') and frame.get('cam_from_world'):
        turn, yaw, pitch = angles(previous['cam_from_world'], frame['cam_from_world'])
        row.update(turn_deg=round(turn, 6), yaw_deg=round(yaw, 6), pitch_deg=round(pitch, 6))
        if dt > 0:
            row['turn_deg_s'] = round(turn / dt, 3)
    for event in frame['events']:
        if event['event'] == 'flow' and event['stage'] == 'live':
            row['live_reason'] = event['reason']
            for key in ('input_points', 'forward_points', 'backward_points', 'inliers'):
                row[key] = event.get(key)
            # Count the live correspondence set before a possible takeover.
            # A failed solve without an inlier count is not a measured drop to zero.
            if row['input_points'] is not None and row['inliers'] is not None:
                lost = row['input_points'] - row['inliers']
                row['lost_points'] = lost
                if adjacent and dt > 0:
                    row['lost_points_s'] = round(lost / dt, 3)
        elif event['event'] == 'takeover' and event['accepted']:
            row['takeover_id'] = event['request_id']
            row['added_points'] = event.get('added_points')
        elif event['event'] == 'request':
            request = requests[event['request_id']]
            for key in ('request_id', 'purpose', 'search', 'local_fallback', 'early', 'match_status', 'match_ms', 'outcome', 'elapsed_ms'):
                row[key] = request.get(key)
    return row


def analyze(path, requests, distribution):
    # The final outcome belongs on the request's source frame, so join after replay analysis.
    values = defaultdict(list)
    status = Counter()
    moving = 0
    previous = None
    with (path.open(encoding='utf-8') as source,
          path.with_name('hloc.motion.csv').open('w', encoding='utf-8', newline='') as output):
        writer = csv.DictWriter(output, FIELDS)
        writer.writeheader()
        for line in source:
            frame = json.loads(line)
            row = measure(previous, frame, requests)
            previous = frame
            writer.writerow(row)
            status[row['mouse_status']] += 1
            if row.get('mouse_path', 0) > 0:
                moving += 1
            for key in METRICS:
                if row.get(key) is not None:
                    values[key].append(row[key])
            if row.get('purpose') == 'refresh' and row.get('outcome') == 'accepted':
                values['refresh_ms'].append(row['elapsed_ms'])
    return dict(mouse_status=dict(status), moving_frames=moving,
                metrics={k: dict(samples=len(values[k]), **distribution(values[k])) for k in METRICS})


def render(motion):
    if not motion:
        return ''
    labels = {'ok': '有效', 'background': '窗口不在前台', 'focus_change': '焦点切换',
              'first': '首帧', 'video': '离线视频', 'unsupported': '输入无法解析或为绝对坐标',
              'clock': '时间未前进', 'unavailable': '鼠标诊断不可用', 'disabled': '未启用'}
    counts = '，'.join(f'{labels[k]} {n} 帧' for k, n in motion['mouse_status'].items())
    parts = ['<h2>HLoc 鼠标移动与镜头转角</h2>',
             f"<p>鼠标采样情况为{counts}。有效帧中有 {motion['moving_frames']} 帧检测到移动。</p>",
             '<table><tr><th>指标</th><th>样本数</th><th>均值</th><th>P50</th><th>P95</th><th>最大</th></tr>']
    for key, label in METRICS.items():
        stats = motion['metrics'][key]
        cells = ['—' if stats[k] is None else f'{stats[k]:.3f}' for k in ('mean', 'p50', 'p95', 'max')]
        parts.append(f"<tr><th>{label}</th><td>{stats['samples']}</td>" +
                     ''.join(f'<td>{cell}</td>' for cell in cells) + '</tr>')
    parts.append('</table><p>转角来自相邻帧的 HLoc 姿态估计。流失按实时跟踪输入点数减去 PnP 内点数计算，'
                 '不计入回放或接管补点。匹配返回含成功、失败和有返回的取消请求，刷新接管仅统计成功刷新。</p>'
                 '<p><a href="hloc.motion.csv">逐帧鼠标、镜头、跟踪点与匹配耗时</a>　'
                 '按失锁帧号查看前后变化。匹配耗时列在发起帧，空值表示缺少可用测量。</p>')
    return ''.join(parts)
