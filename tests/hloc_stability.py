"""Analyze only measured HLoc frames. The worker sends events in causal order."""
from collections import Counter
import csv
import json

from tests import hloc_motion


REASONS = {
    'forward': '正向光流点不足', 'backward': '反向校验点不足',
    'pose_failed': 'PnP 求解失败', 'few_inliers': 'PnP 内点不足',
    'small_coverage': '覆盖面积不足', 'reprojection_error': '重投影误差过大',
}
STAGES = {'live': '实时跟踪', 'background': '后台回放', 'foreground': '主线程补帧'}
OUTCOMES = {
    'unmatched': '匹配失败', 'replay_failed': '回放跟踪失败', 'expired': '历史过期',
    'rejected': '接管点数不足', 'accepted': '已接管', 'cancelled': '取消', 'pending': '未结束',
}
REQUEST_FIELDS = (
    'request_id', 'frame', 'loss_frame', 'purpose', 'search', 'local_fallback', 'tracked_points', 'keypoints',
    'match_status', 'match_ms', 'caught_up_ms', 'background_flow_ms', 'foreground_flow_ms',
    'match_points', 'background_steps', 'foreground_steps', 'deferred', 'outcome', 'stage',
    'reason', 'end_sequence', 'end_frame', 'elapsed_ms', 'candidate_points', 'minimum', 'active_points',
    'early', 'signal', 'input_path_100ms', 'lifetime_ms', 'lead_ms', 'added_points', 'final_points',
    'lookahead',
)
LOSS_FIELDS = (
    'sequence', 'frame', 'reason', 'requests', 'matched', 'replay_failed', 'expired', 'rejected',
    'restored_frame', 'track_ms', 'takeover_id', 'fresh_frame', 'fresh_ms',
)


def write_csv(path, fields, rows):
    with path.open('w', newline='', encoding='utf-8') as out:
        writer = csv.DictWriter(out, fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def update_request(request, event):
    name = event['event']
    elapsed = round((event['at'] - request['at']) * 1000, 3)
    if name == 'match':
        request.update(match_status=event['status'], search=event['search'] or request.get('search'),
                       match_ms=elapsed, match_points=event['points'], keypoints=event.get('keypoints'))
    if name == 'caught_up':
        request['caught_up_ms'] = elapsed
    if name == 'flow':
        request[event['stage'] + '_steps'] += 1
        request[event['stage'] + '_flow_ms'] += event['elapsed_ms']
    if name == 'deferred':
        request['deferred'] += 1
    # A refresh can be cancelled after a worker finished but before its result was consumed.
    if name == 'cancelled':
        outcome = 'cancelled'
    elif request['outcome'] != 'pending':
        return
    elif name == 'match' and event['status'] != 'matched':
        outcome = 'cancelled' if event['status'] == 'cancelled' else 'unmatched'
    elif name == 'flow' and event['reason'] != 'passed':
        outcome = 'replay_failed'
    elif name == 'expired':
        outcome = 'expired'
    elif name == 'takeover':
        outcome = 'accepted' if event['accepted'] else 'rejected'
        request.update(candidate_points=event['points'], minimum=event['minimum'],
                       active_points=event['active_points'], added_points=event.get('added_points'),
                       final_points=event['points'] + event.get('added_points', 0) if event['accepted'] else None)
    else:
        return
    request.update(outcome=outcome, end_sequence=event['sequence'], elapsed_ms=elapsed,
                   stage=event.get('stage', name), reason=event.get('reason', event.get('status')))


def request_stats(rows):
    counts = Counter(row['outcome'] for row in rows)
    return dict(requests=len(rows), matched=sum(row.get('match_status') == 'matched' for row in rows),
                deferred=sum(row['deferred'] for row in rows),
                **{name: counts[name] for name in OUTCOMES})


def analyze(path, distribution):
    flow = {stage: Counter() for stage in STAGES}
    requests = {}
    captures = {}
    losses = []
    waiting = []
    inherited = set()
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            frame = json.loads(line)
            sequence, capture, received = frame['sequence'], frame['frame'], frame['received']
            captures[sequence] = capture
            takeover = None
            for event in frame['events']:
                name = event['event']
                if name == 'flow':
                    stage, reason = event['stage'], event['reason']
                    flow[stage][reason] += 1
                    if stage == 'live':
                        if reason != 'passed':
                            loss = dict(sequence=sequence, frame=capture, reason=reason,
                                        received=received, attempts=[])
                            losses.append(loss)
                            waiting.append(loss)
                        continue
                key = event['request_id']
                if name == 'request':
                    purpose = event['recovery'] or ('refresh' if event['tracked_points'] else 'initial')
                    requests[key] = dict(request_id=key, frame=event['frame'], purpose=purpose,
                                         tracked_points=event['tracked_points'], at=event['at'],
                                         early=event.get('early'), signal=event.get('signal'),
                                         lookahead=event.get('lookahead'),
                                         input_path_100ms=event.get('input_path_100ms'),
                                         lifetime_ms=event.get('lifetime_ms'), lead_ms=event.get('lead_ms'),
                                         search=event.get('search'), local_fallback=event.get('local_fallback', False),
                                         background_steps=0, foreground_steps=0, deferred=0,
                                         background_flow_ms=0., foreground_flow_ms=0., outcome='pending')
                    if event['recovery'] and losses and 'track_ms' not in losses[-1]:
                        requests[key]['loss_frame'] = losses[-1]['frame']
                        losses[-1]['attempts'].append(requests[key])
                if name == 'takeover' and event['accepted']:
                    takeover = key
                if key in requests:
                    update_request(requests[key], event)
                else:
                    # A match submitted during warmup can still supply an in-window pose.
                    inherited.add(key)

            if losses and 'track_ms' not in losses[-1] and frame['active_points']:
                loss = losses[-1]
                loss.update(restored_frame=capture, track_ms=round((received - loss['received']) * 1000, 3),
                            takeover_id=takeover)
            if frame['fresh']:
                for loss in waiting:
                    loss.update(fresh_frame=capture, fresh_ms=round((received - loss['received']) * 1000, 3))
                waiting.clear()

    rows = list(requests.values())
    for row in rows:
        row['end_frame'] = captures.get(row.get('end_sequence'))
        for field in ('background_flow_ms', 'foreground_flow_ms'):
            row[field] = round(row[field], 3)
    for loss in losses:
        loss.update(request_stats(loss.pop('attempts')))
    write_csv(path.with_name('hloc.requests.csv'), REQUEST_FIELDS, rows)
    write_csv(path.with_name('hloc.losses.csv'), LOSS_FIELDS, losses)
    stages = {}
    for stage, counts in flow.items():
        stages[stage] = dict(steps=sum(counts.values()), passed=counts['passed'],
                             failures=sum(counts.values()) - counts['passed'],
                             reasons={reason: counts[reason] for reason in REASONS})
    recovered = [loss['track_ms'] for loss in losses if 'track_ms' in loss]
    fresh = [loss['fresh_ms'] for loss in losses if 'fresh_ms' in loss]
    longest = sorted(losses, key=lambda loss: loss.get('track_ms', float('inf')), reverse=True)[:5]
    refresh = {}
    for mode in ('local', 'global', 'fallback'):
        group = [r for r in rows if r['purpose'] == 'refresh' and
                 ('fallback' if r['local_fallback'] else r['search']) == mode]
        accepted = [r for r in group if r['outcome'] == 'accepted']
        early = [r for r in group if r.get('early')]
        refresh[mode] = dict(request_stats(group),
                             early=len(early), early_accepted=sum(r['outcome'] == 'accepted' for r in early),
                             early_signals=dict(Counter(r['signal'] for r in early)),
                             merged=sum(bool(r.get('added_points')) for r in accepted),
                             added_points=distribution([r['added_points'] for r in accepted if r.get('added_points') is not None]),
                             final_points=distribution([r['final_points'] for r in accepted]),
                             match_ms=distribution([r['match_ms'] for r in group if r.get('match_status') == 'matched']),
                             takeover_ms=distribution([r['elapsed_ms'] for r in accepted]),
                             takeover_points=distribution([r['candidate_points'] for r in accepted]))
    scheduling = dict(lookahead=sum(bool(r.get('lookahead')) for r in rows),
                      stale_turn=sum(r.get('reason') == 'stale_turn' for r in rows),
                      mouse_stop=sum(r.get('reason') == 'mouse_stop' for r in rows))
    return dict(frames=len(captures), flow=stages, all_requests=request_stats(rows), refresh=refresh,
                scheduling=scheduling,
                motion=hloc_motion.analyze(path, requests, distribution),
                longest_losses=[{key: loss.get(key) for key in LOSS_FIELDS} for loss in longest],
                relocalization=request_stats([r for r in rows if r['purpose'] in ('probe', 'global')]),
                inherited_requests=len(inherited), losses=len(losses), recovered=len(recovered),
                same_frame=sum(loss['frame'] == loss.get('restored_frame') for loss in losses),
                unrecovered=len(losses) - len(recovered),
                time_to_track_ms=distribution(recovered), time_to_fresh_ms=distribution(fresh),
                without_fresh=len(losses) - len(fresh))


def render(stability):
    if not stability:
        return ''
    flow = stability['flow']

    def row(label, values):
        return f'<tr><th>{label}</th>' + ''.join(f'<td>{v}</td>' for v in values) + '</tr>'

    parts = ['<h2>HLoc 稳定性分析</h2>',
             f"<p>诊断覆盖 {stability['frames']} 帧。实时跟踪丢失 {stability['losses']} 次，"
             f"其中同帧救回 {stability['same_frame']} 次，结束时仍未恢复 {stability['unrecovered']} 次。</p>",
             '<table>', row('检查项', STAGES.values()),
             row('尝试步数', [flow[s]['steps'] for s in STAGES]),
             row('失败步数', [flow[s]['failures'] for s in STAGES])]
    for key, label in REASONS.items():
        parts.append(row(label, [flow[s]['reasons'][key] for s in STAGES]))
    parts.extend(['</table><h3>从地图匹配到接管</h3><table>',
                  row('请求范围', ['请求', '匹配成功', *OUTCOMES.values(), '延期次数'])])
    for key, label in [('all_requests', '全部'), ('relocalization', '失锁重定位')]:
        data = stability[key]
        parts.append(row(label, [data['requests'], data['matched'], *(data[k] for k in OUTCOMES),
                                 data['deferred']]))
    parts.append(f"</table><p>全部含首次定位和跟踪刷新。失锁重定位仅含 probe 和 global 请求。"
                 f"匹配成功仍需回放和接管，延期可多次发生。另有 {stability['inherited_requests']} 个"
                 "计时前发起的请求，仅计入测量期内的跟踪步数和恢复情况。</p>")
    if stability.get('refresh'):
        parts.extend(['<h3>跟踪期间的地图刷新</h3><table>',
                      row('刷新方式', ['请求', '匹配成功', '接管', '取消', '匹配 P50 ms',
                                       '接管 P50 ms', '接管 P95 ms', '接管点数 P50'])])
        for mode, label in [('local', '局部'), ('global', '全局'), ('fallback', '局部失败后全局回退')]:
            group = stability['refresh'][mode]
            times = [group['match_ms']['p50'], group['takeover_ms']['p50'],
                     group['takeover_ms']['p95'], group['takeover_points']['p50']]
            parts.append(row(label, [group['requests'], group['matched'], group['accepted'], group['cancelled'],
                                     *['—' if x is None else f'{x:.1f}' for x in times]]))
        parts.append('</table><p>匹配耗时仅统计匹配成功的请求。接管耗时从该请求发起算起，含回放，'
                     '仅统计接管成功的请求。表中接管点数为合并前的候选点数。全局回退耗时不含之前失败的局部请求。</p>')
        local = stability['refresh']['local']
        if local.get('requests') and 'early' in local:
            signals = local['early_signals']
            parts.append(f"<p>提前发起局部匹配 {local['early']} 次，成功接管 {local['early_accepted']} 次。"
                         f"主要信号为鼠标 {signals.get('mouse', 0)} 次、转角 {signals.get('turn', 0)} 次、"
                         f"掉点 {signals.get('flow', 0)} 次。保留旧点 {local['merged']} 次，"
                         f"每次局部接管新增旧点 P50 为 {local['added_points']['p50'] or 0}，"
                         f"合并后总点数 P50 为 {local['final_points']['p50'] or '—'}。</p>")
    if 'scheduling' in stability:
        schedule = stability['scheduling']
        parts.append(f"<p>按预测朝向选择局部参考图 {schedule['lookahead']} 次，"
                     f"高速转镜取消旧搜索 {schedule['stale_turn']} 次，"
                     f"鼠标急停取消旧搜索 {schedule['mouse_stop']} 次。</p>")
    parts.extend(['<h3>丢失后的恢复耗时</h3><table>',
                  row('恢复条件', ['已恢复', '未恢复', '平均 ms', 'P95 ms', '最长 ms'])])
    for key, label, missing in [('time_to_track_ms', '重新跟踪', 'unrecovered'),
                                ('time_to_fresh_ms', '收到新鲜玩家坐标', 'without_fresh')]:
        values = stability[key]
        times = ['—' if values[k] is None else f'{values[k]:.1f}' for k in ('mean', 'p95', 'max')]
        parts.append(row(label, [stability['losses'] - stability[missing], stability[missing], *times]))
    parts.append('</table><p>从收到失锁帧起算，同帧恢复记为 0。未恢复不计入耗时。新鲜坐标要求延迟不超过 500 ms。</p>')
    if stability['longest_losses']:
        parts.extend(['<h3>最长失锁记录</h3><p>最多展示 5 次，未恢复的排在最前。请求数仅计算本次失锁后发起的重定位。</p><table>',
                      row('采集帧', ['原因', '重定位请求', '匹配成功', '回放失败', '过期', '接管拒绝',
                                    '接管请求 ID', '跟踪 ms', '坐标 ms'])])
        for loss in stability['longest_losses']:
            cells = [REASONS[loss['reason']], loss['requests'], loss['matched'], loss['replay_failed'],
                     loss['expired'], loss['rejected'], loss['takeover_id'], loss['track_ms'], loss['fresh_ms']]
            parts.append(row(loss['frame'], ['—' if v is None else v for v in cells]))
        parts.append('</table>')
    parts.append('<p><a href="hloc.tracking.jsonl">逐帧跟踪与回放</a>　'
                 '<a href="hloc.requests.csv">逐次匹配与接管</a>　'
                 '<a href="hloc.losses.csv">逐次失锁与恢复</a></p>')
    return ''.join(parts) + hloc_motion.render(stability.get('motion'))
