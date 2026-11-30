"""离线版本库：原子发布、整包换版、同步失败保留上一版。

写入顺序固定为「临时文件 → 校验 → 原子改名」，任何一步抛错都不会触碰
正在服务的 active 版本；网点与路段在同一文件内整体替换，不存在半成品混版。
"""

import json
import os
from pathlib import Path

from .contracts import BundleError
from .package import load_bundle

ACTIVE_FILE = 'active_package.json'
ARCHIVE_DIR = 'versions'


class PackageStore:
    def __init__(self, root):
        self.root = Path(root)
        self.active_path = self.root / ACTIVE_FILE
        self.archive = self.root / ARCHIVE_DIR

    # ---- 读取 ----------------------------------------------------------
    def active(self):
        if not self.active_path.exists():
            raise BundleError('本地没有已发布的离线包')
        with self.active_path.open(encoding='utf-8') as stream:
            return load_bundle(json.load(stream))

    def has_active(self):
        return self.active_path.exists()

    def active_version(self):
        return None if not self.has_active() else self.active().package_id

    # ---- 发布与同步 ----------------------------------------------------
    def publish(self, bundle):
        """新包先写临时文件并完整校验，再原子替换 active；失败时 active 原样保留。"""
        if self.active_version() == bundle.package_id:
            raise BundleError(f'版本已存在，拒绝重复发布：{bundle.package_id}')
        self.root.mkdir(parents=True, exist_ok=True)
        self.archive.mkdir(exist_ok=True)
        payload = bundle.as_bundle()
        staging = self.root / f'.{ACTIVE_FILE}.{os.getpid()}.tmp'
        try:
            with staging.open('w', encoding='utf-8') as stream:
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            load_bundle(self._read_json(staging))  # 落盘后再验一次，坏包不允许改名
            backup = self.active_path.read_bytes() if self.active_path.exists() else None
            os.replace(staging, self.active_path)
            history = self.archive / f'{bundle.package_id}.json'
            with history.open('w', encoding='utf-8') as stream:
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
            return {'published': bundle.package_id,
                    'previous_version': self._version_of_bytes(backup)}
        except Exception:
            if staging.exists():
                staging.unlink()
            raise

    def sync(self, data):
        """模拟断网恢复后的对端同步：装载失败一律保留上一版。"""
        try:
            bundle = load_bundle(data)
        except BundleError:
            return {'synced': False, 'kept_version': self.active_version(),
                    'reason': '同步包校验失败，已保留上一版'}
        if self.active_version() == bundle.package_id:
            return {'synced': True, 'published': bundle.package_id,
                    'previous_version': bundle.package_id, 'note': '版本已存在，保持当前版'}
        outcome = self.publish(bundle)
        return {'synced': True, **outcome}

    # ---- 内部 ----------------------------------------------------------
    @staticmethod
    def _read_json(path):
        with path.open(encoding='utf-8') as stream:
            return json.load(stream)

    @staticmethod
    def _version_of_bytes(blob):
        if blob is None:
            return None
        try:
            return json.loads(blob).get('package_id')
        except (ValueError, OSError):
            return None
