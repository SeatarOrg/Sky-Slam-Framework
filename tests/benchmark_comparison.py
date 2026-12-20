"""Compare completed benchmark summaries, including reports predating the menu."""
from datetime import datetime
from html import escape
import json
import math
from urllib.parse import quote


def describe(summary):
    models = '+'.join(summary['workers']).upper()
    if summary.get('map_viewer', True):
        models += '+点云'
    if summary.get('yolo_overlay') and not summary.get('map_viewer'):
        models += '+检测框'
    if 'yolo' in summary['workers']:
        models += f" (限 {summary.get('yolo_fps', 10)} FPS)"
    return f"{models}　{summary['measured_seconds']:g}s　{summary['map']}　{summary.get('source', '来源未记录')}"


def metrics(kind, data):
    values = [data['result_frames_per_second'], data['compute_ms']['mean'],
              data['end_to_end_ms']['p95'], data['end_to_end_ms']['p99']]
    if kind == 'hloc':
        values.extend((100 * data['fresh_player_positions'] / data['processed_frames'],
                       1000 * data['max_fresh_position_gap_seconds']))
    if not all(math.isfinite(v) for v in values):
        raise ValueError('Invalid benchmark values')
    return values


def compare(root, results, title):
    baseline = {}
    rows = []
    for directory, summary in results:
        label = describe(summary)
        print(f'\n{directory.name}　{label}')
        for kind, data in summary['workers'].items():
            values = metrics(kind, data)
            previous = baseline.get(kind)
            baseline.setdefault(kind, values)
            cells = [f'{value:.2f}' for value in values]
            if previous:
                cells = [f'{text} ({value - old:+.2f})' for text, value, old in zip(cells, values, previous)]
            detail = f'，新鲜坐标占比 % {cells[4]}，最长间隔 ms {cells[5]}' if kind == 'hloc' else ''
            print(f'  {kind.upper()}　FPS {cells[0]}，平均计算 ms {cells[1]}，P95 ms {cells[2]}，P99 ms {cells[3]}{detail}')
            link = f'../{quote(directory.name)}/report.html'
            cells += ['—'] * (6 - len(cells))
            rows.append(f'<tr><td><a href="{link}">{escape(directory.name)}</a><br>{escape(label)}</td>'
                        f'<th>{escape(kind.upper())}</th>' + ''.join(f'<td>{v}</td>' for v in cells) + '</tr>')
    note = '括号内为相对该模型首次出现时的差值，比例差按百分点计算。不同来源、场景、时长或点云显示设置会影响比较。'
    print(note)
    directory = root / datetime.now().strftime('compare-%Y%m%d-%H%M%S-%f')
    directory.mkdir(parents=True)
    report = directory / 'comparison.html'
    report.write_text(f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>{escape(title)}</title><style>body{{font:15px system-ui;color:#18263a;margin:3%}}
table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}th,td{{padding:12px;text-align:left;border-bottom:1px solid #ccd6df}}
thead,tr:nth-child(even){{background:#f0f5fa}}a{{color:#1261a1}}</style>
<h1>{escape(title)}</h1><p>{note}</p><table><thead><tr><th>报告与配置</th><th>模型</th><th>FPS</th>
<th>平均计算 ms</th><th>端到端 P95 ms</th><th>端到端 P99 ms</th><th>新鲜坐标 %</th><th>最长坐标间隔 ms</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></html>''', encoding='utf-8')
    print(f'对比报告已保存到 {report}')
    return report


def history(root):
    results = []
    for path in sorted(root.glob('*/summary.json'), reverse=True):
        try:
            item = json.loads(path.read_text(encoding='utf-8'))
            if item['status'] != 'complete' or not item['workers']:
                continue
            label = describe(item)
            for kind, data in item['workers'].items():
                metrics(kind, data)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            print(f'跳过无法解析的报告 {path.parent.name}')
            continue
        results.append((path.parent, item))
        print(f'{len(results):2}. {path.parent.name}　{label}')
    if len(results) < 2:
        print('至少需要两份完整测试报告。')
        return
    while True:
        answer = input('输入基准和对照编号，用空格分隔（回车比较最近两次，0 返回）：').strip()
        if answer == '0':
            return
        try:
            first, second = map(int, (answer or '2 1').split())
            if 1 <= first <= len(results) and 1 <= second <= len(results) and first != second:
                break
        except ValueError:
            pass
        print('请选择两个不同的有效编号。')
    return compare(root, [results[first - 1], results[second - 1]], '历史性能对比')
