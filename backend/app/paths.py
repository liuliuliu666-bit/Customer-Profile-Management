"""后端模块共用的仓库路径。源码搬迁时原件、数据库和导出仍以仓库根目录为基准。"""
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
