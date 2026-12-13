"""Read stage markers and HLoc's CR-delimited tqdm output without blocking Tk."""
import re
from time import monotonic


class PrepareProgress:
    stages = {
        'Loading reference model': '读取参考模型',
        'Validating reference images': '校验原始图片',
        'Checking cloud alignment': '校验点云坐标',
        'Extracting SuperPoint': '提取 SuperPoint 特征',
        'Selecting covisible pairs': '选择共视图像对',
        'Matching reference pairs': '匹配图像对',
        'Building feature model': '建立特征模型',
        'Importing features into the database': '导入特征',
        'Importing matches into the database': '导入匹配',
        'Performing geometric verification': '几何校验',
        'Running 3D triangulation': '三角化',
        'Loading cached feature model': '复用已建模型',
        'Extracting NetVLAD': '提取 NetVLAD 检索描述子',
    }
    bar = re.compile(r'(\d+)%\|[^\r\n]*?\|\s*(\d+)/(\d+)\s*\[[^\]]*?<([\d:]+|\?)')

    def __init__(self):
        self.offset = 0
        self.partial = b''
        self.stage = '启动建图环境'
        self.detail = ''
        self.started = monotonic()

    def update(self, path):
        with path.open('rb') as stream:
            stream.seek(self.offset)
            chunk = stream.read(65536)
            self.offset = stream.tell()
        if chunk:
            lines = re.split(b'[\r\n]', self.partial + chunk)
            self.partial = lines.pop()[-4096:]
            for raw in lines:
                self.parse(raw)
            # tqdm flushes a complete bar without a trailing newline.
            if b']' in self.partial:
                self.parse(self.partial)
        return self.stage + self.detail

    def parse(self, raw):
        text = raw.decode('utf-8', errors='replace')
        for marker, label in self.stages.items():
            if marker in text:
                self.stage, self.detail = label, ''
                return
        match = self.bar.search(text)
        if match:
            percent, done, total, eta = match.groups()
            self.detail = f'  {done}/{total}（{percent}%）'
            if eta != '?' and done != total:
                self.detail += f' · 本阶段剩约 {eta}'
