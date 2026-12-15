"""测试临时目录统一建在仓库内被 Git 忽略的 .local/testtmp。

TMP/TEMP 环境被指到仓库根时，tempfile 默认目录会把 tmp*/sorting-people-*
散落到仓库根目录；固定在被忽略目录内可保证根目录不再出现这类残留。
正常退出时各测试仍只清理自己创建的路径，异常终止的残留留在 .local 下。
"""
from pathlib import Path
import tempfile

TEST_TMP = Path(__file__).resolve().parents[2] / ".local" / "testtmp"


def temporary_directory(**kwargs):
    """等价于 tempfile.TemporaryDirectory，但目录固定在 .local/testtmp 内。"""
    TEST_TMP.mkdir(parents=True, exist_ok=True)
    # Windows 在 SQLite/WAL 句柄刚释放时可能短暂占用文件；保留残目录，
    # 避免清理竞态把已通过的断言变成本地测试错误。
    kwargs.setdefault("ignore_cleanup_errors", True)
    return tempfile.TemporaryDirectory(dir=TEST_TMP, **kwargs)


def mkdtemp(prefix):
    """等价于 tempfile.mkdtemp(prefix=...)，返回 Path，目录固定在 .local/testtmp 内。"""
    TEST_TMP.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=TEST_TMP))
