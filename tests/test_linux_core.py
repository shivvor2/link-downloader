"""Linux/WSL 无头核心的离线测试：只用标准库，不联网、不用真实凭据。

覆盖：可执行文件发现（自带优先 / PATH 兜底 / Windows 后缀不变）、LINKDL_DATA_DIR 覆盖、
明文凭据 opt-in（拒绝写入/读取、开启后 0o600/0o700 读写回环）、Windows DPAPI 与
Android Keystore 路径不变（用替身，不碰真实系统加密）。

运行（仓库根目录）：
    python -m unittest tests.test_linux_core -v
或：
    python tests/test_linux_core.py
"""
import contextlib
import importlib
import os
import stat
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# 导入 app.config 前先把数据目录指到临时文件夹：不落本机的真实数据目录
if not (os.environ.get('LINKDL_DATA_DIR') or '').strip():
    os.environ['LINKDL_DATA_DIR'] = tempfile.mkdtemp(prefix='vd-linux-core-test-')

from app import bilibili, config, core, danmaku, secure_store  # noqa: E402


def _touch(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(b'fake-binary')
    os.chmod(path, 0o755)
    return path


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


@contextlib.contextmanager
def _reloaded_config(updates, removals=()):
    """在给定环境下重载 app.config，结束后恢复原环境并再次重载。"""
    keys = set(updates) | set(removals)
    saved = {k: os.environ.get(k) for k in keys}
    try:
        for k in removals:
            os.environ.pop(k, None)
        os.environ.update(updates)
        importlib.reload(config)
        yield config
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(config)


@contextlib.contextmanager
def _reloaded_bilibili(updates, removals=()):
    """在给定环境下依次重载 app.config 和 app.bilibili（后者从 config 取数据目录），
    结束后恢复原环境并再次重载两者。不碰任何真实凭据文件，只检查模块级路径常量。"""
    keys = set(updates) | set(removals)
    saved = {k: os.environ.get(k) for k in keys}
    try:
        for k in removals:
            os.environ.pop(k, None)
        os.environ.update(updates)
        importlib.reload(config)
        importlib.reload(bilibili)
        yield bilibili
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(config)
        importlib.reload(bilibili)


# ---------------------------------------------------------------- 可执行文件发现


class ExecutableDiscoveryTest(unittest.TestCase):
    def test_posix_bundled_without_suffix_wins(self):
        with tempfile.TemporaryDirectory() as d:
            bundled = _touch(os.path.join(d, 'ffmpeg'))
            with mock.patch.object(config.os, 'name', 'posix'):
                self.assertEqual(config.executable_name('ffmpeg'), 'ffmpeg')
                self.assertEqual(config.find_executable('ffmpeg', (d,)), bundled)
                self.assertEqual(config.resolve_executable('ffmpeg', (d,)), bundled)

    def test_posix_path_fallback(self):
        with tempfile.TemporaryDirectory() as bindir:
            fake = _touch(os.path.join(bindir, 'ffmpeg'))
            with mock.patch.object(config.os, 'name', 'posix'), \
                    mock.patch.dict(os.environ, {'PATH': bindir + os.pathsep + '/nonexistent'}):
                self.assertEqual(config.find_executable('ffmpeg', ()), fake)
                self.assertEqual(config.find_executable('ffprobe', ()), None)

    def test_posix_ffmpeg_dir_falls_back_to_system_dir(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as bindir:
            _touch(os.path.join(bindir, 'ffmpeg'))
            with mock.patch.object(config, 'ROOT', root), \
                    mock.patch.object(config.os, 'name', 'posix'), \
                    mock.patch('shutil.which', lambda n: os.path.join(bindir, n)
                               if os.path.isfile(os.path.join(bindir, n)) else None):
                self.assertEqual(config.ffmpeg_dir(), bindir)
                self.assertEqual(config.ffmpeg_path(), os.path.join(bindir, 'ffmpeg'))

    def test_windows_bundled_exe_preserved(self):
        with tempfile.TemporaryDirectory() as root:
            bundled = _touch(os.path.join(root, 'ffmpeg', 'ffmpeg.exe'))
            with mock.patch.object(config, 'ROOT', root), \
                    mock.patch.object(config.os, 'name', 'nt'):
                self.assertEqual(config.executable_name('ffmpeg'), 'ffmpeg.exe')
                self.assertEqual(config.executable_name('ffmpeg.exe'), 'ffmpeg.exe')
                self.assertEqual(config.ffmpeg_dir(), os.path.join(root, 'ffmpeg'))
                self.assertEqual(config.ffmpeg_path(), bundled)
                self.assertEqual(config.find_executable('ffmpeg', (os.path.join(root, 'ffmpeg'),)), bundled)

    def test_not_found_returns_none(self):
        with mock.patch('shutil.which', return_value=None):
            self.assertIsNone(config.find_executable('ffmpeg'))
            self.assertIsNone(config.ffprobe_path())


# ---------------------------------------------------------------- 数据目录覆盖


class DataDirOverrideTest(unittest.TestCase):
    def test_data_root_uses_env_override(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, 'mydata')
            with mock.patch.dict(os.environ, {'LINKDL_DATA_DIR': target}):
                self.assertEqual(config.data_root(), target)

    def test_data_root_falls_back_without_override(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {'APPDATA': d}, clear=False):
                os.environ.pop('LINKDL_DATA_DIR', None)
                try:
                    self.assertEqual(config.data_root(), os.path.join(d, 'VideoDownloader'))
                finally:
                    pass

    def test_reloaded_module_data_follows_env(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, 'override')
            with _reloaded_config({'LINKDL_DATA_DIR': target}) as cfg:
                self.assertEqual(cfg.DATA, target)
                self.assertEqual(cfg.CONFIG_PATH, os.path.join(target, 'config.json'))
            # 恢复后回到导入时的数据目录（本测试文件顶部的临时目录）
            self.assertNotEqual(config.DATA, target)


# ---------------------------------------------------------------- B站登录文件跟随数据目录

class BilibiliDataDirTest(unittest.TestCase):
    def test_cookie_and_meta_paths_follow_linkdl_data_dir(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, 'bili-data')
            with _reloaded_bilibili({'LINKDL_DATA_DIR': target}) as bili:
                self.assertEqual(bili.DATA_DIR, target)
                self.assertEqual(bili.DATA_DIR, config.DATA)
                self.assertEqual(bili.COOKIE_PATH, os.path.join(target, 'bilibili.bin'))
                self.assertEqual(bili.META_PATH, os.path.join(target, 'bilibili_meta.bin'))
            # 环境恢复后不再指向刚才的临时目录
            self.assertNotEqual(bilibili.DATA_DIR, target)
            self.assertNotEqual(bilibili.COOKIE_PATH, os.path.join(target, 'bilibili.bin'))
            self.assertNotEqual(bilibili.META_PATH, os.path.join(target, 'bilibili_meta.bin'))

    def test_cookie_and_meta_paths_default_without_override(self):
        # 未设置 LINKDL_DATA_DIR 时保持原有默认：%APPDATA%\VideoDownloader（Linux 上即 ~/VideoDownloader）
        with tempfile.TemporaryDirectory() as appdata:
            with _reloaded_bilibili({'APPDATA': appdata}, removals=('LINKDL_DATA_DIR',)) as bili:
                default = os.path.join(appdata, 'VideoDownloader')
                self.assertEqual(bili.DATA_DIR, default)
                self.assertEqual(bili.DATA_DIR, config.DATA)
                self.assertEqual(bili.COOKIE_PATH, os.path.join(default, 'bilibili.bin'))
                self.assertEqual(bili.META_PATH, os.path.join(default, 'bilibili_meta.bin'))


# ---------------------------------------------------------------- 明文凭据 opt-in


class PlaintextCredentialTest(unittest.TestCase):
    def setUp(self):
        self._backend = secure_store._backend
        secure_store._backend = None
        self._env = os.environ.pop('LINKDL_ALLOW_PLAINTEXT_CREDENTIALS', None)

    def tearDown(self):
        secure_store._backend = self._backend
        if self._env is None:
            os.environ.pop('LINKDL_ALLOW_PLAINTEXT_CREDENTIALS', None)
        else:
            os.environ['LINKDL_ALLOW_PLAINTEXT_CREDENTIALS'] = self._env

    def test_posix_refuses_plain_write_and_read_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'sub', 'creds.bin')
            with mock.patch.object(secure_store.os, 'name', 'posix'):
                self.assertFalse(secure_store.available())
                with self.assertRaises(OSError):
                    secure_store.protect(b'secret')
                with self.assertRaises(OSError):
                    secure_store.write(path, b'secret')
                self.assertFalse(os.path.exists(path))
                # 已存在的明文文件也不会被静默读出
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'wb') as f:
                    f.write(secure_store.MAGIC_PLAIN + b'secret')
                with self.assertRaises(OSError):
                    secure_store.unprotect(secure_store.MAGIC_PLAIN + b'secret')
                self.assertIsNone(secure_store.read(path))
                self.assertEqual(secure_store.read_json(path, 'fallback'), 'fallback')

    def test_posix_plain_opt_in_roundtrip_and_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'sub', 'creds.bin')
            with mock.patch.object(secure_store.os, 'name', 'posix'), \
                    mock.patch.dict(os.environ, {'LINKDL_ALLOW_PLAINTEXT_CREDENTIALS': '1'}):
                secure_store.write(path, b'secret')
                with open(path, 'rb') as f:
                    self.assertEqual(f.read(), secure_store.MAGIC_PLAIN + b'secret')
                self.assertEqual(secure_store.read(path), b'secret')
                secure_store.write_json(path, {'k': 'v'})
                self.assertEqual(secure_store.read_json(path), {'k': 'v'})
                if os.name == 'posix':
                    self.assertEqual(_mode(path), 0o600)
                    self.assertEqual(_mode(os.path.dirname(path)), 0o700)

    def test_opt_in_requires_exactly_1(self):
        with mock.patch.object(secure_store.os, 'name', 'posix'), \
                mock.patch.dict(os.environ, {'LINKDL_ALLOW_PLAINTEXT_CREDENTIALS': '0'}):
            with self.assertRaises(OSError):
                secure_store.protect(b'x')

    def test_windows_dpapi_path_unchanged(self):
        # 用替身 DPAPI（逆序），不碰真实系统加密；不需要明文 opt-in
        with mock.patch.object(secure_store.os, 'name', 'nt'), \
                mock.patch.object(secure_store, 'dpapi', lambda data, protect: data[::-1]):
            self.assertTrue(secure_store.available())
            blob = secure_store.protect(b'abc')
            self.assertEqual(blob, secure_store.MAGIC + b'cba')
            self.assertEqual(secure_store.unprotect(blob), b'abc')

    def test_android_keystore_backend_unchanged(self):
        secure_store.set_backend(lambda b: b[::-1], lambda b: b[::-1])
        try:
            with mock.patch.object(secure_store.os, 'name', 'posix'):
                self.assertTrue(secure_store.available())
                blob = secure_store.protect(b'xyz')
                self.assertEqual(blob, secure_store.MAGIC + b'zyx')
                self.assertEqual(secure_store.unprotect(blob), b'xyz')
        finally:
            secure_store._backend = None


# ---------------------------------------------------------------- core / danmaku 接入


class CoreRuntimeWiringTest(unittest.TestCase):
    def test_js_runtimes_system_discovery_preserved(self):
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.object(core, 'ROOT', root), \
                    mock.patch.object(core.runtime_update, 'supported', return_value=False), \
                    mock.patch('shutil.which', lambda n: '/usr/bin/' + n):
                runtimes = core._find_js_runtimes(verify=False)
            self.assertIn('deno', runtimes)
            self.assertIn('node', runtimes)
            self.assertIn('bun', runtimes)

    def test_js_runtimes_bundled_posix_without_suffix(self):
        with tempfile.TemporaryDirectory() as root:
            bundled = _touch(os.path.join(root, 'runtime', 'node'))
            with mock.patch.object(core, 'ROOT', root), \
                    mock.patch.object(core.runtime_update, 'supported', return_value=False), \
                    mock.patch.object(core.os, 'name', 'posix'), \
                    mock.patch('shutil.which', return_value=None):
                runtimes = core._find_js_runtimes(verify=False)
            self.assertEqual(runtimes.get('node'), {'path': bundled})

    def _burn_task(self, tmp):
        task = SimpleNamespace(
            id=1, section=None,
            filepath=os.path.join(tmp, 'v.mp4'), overwrite=False, _stop=None,
            extras=[], burned_path='', stage='',
            option=SimpleNamespace(streams=[], kind='video'),
            video=SimpleNamespace(info={}),
        )
        mgr = core.DownloadManager.__new__(core.DownloadManager)
        mgr.log = lambda level, msg: None
        mgr.on_update = lambda t: None
        settings = SimpleNamespace(danmaku_fps=60, danmaku_4k_60=True, keep_original=True)
        return mgr, task, settings

    def test_burn_danmaku_uses_resolved_ffmpeg_not_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, task, settings = self._burn_task(tmp)
            seen = {}

            def fake_burn(ff, video, ass, out, **kw):
                seen['ff'] = ff

            with mock.patch.object(core, 'ffmpeg_path', return_value='/usr/bin/ffmpeg'), \
                    mock.patch.object(core.danmaku, 'burn', fake_burn):
                mgr._burn_danmaku(task, os.path.join(tmp, 'v'), settings)
            self.assertEqual(seen.get('ff'), '/usr/bin/ffmpeg')
            self.assertEqual(task.burned_path, os.path.join(tmp, 'v [弹幕版].mp4'))

    def test_burn_danmaku_skips_when_ffmpeg_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, task, settings = self._burn_task(tmp)
            with mock.patch.object(core, 'ffmpeg_path', return_value=None), \
                    mock.patch.object(core.danmaku, 'burn', side_effect=AssertionError('should not run')):
                mgr._burn_danmaku(task, os.path.join(tmp, 'v'), settings)
            self.assertEqual(task.burned_path, '')

    def test_danmaku_ffprobe_sibling_posix(self):
        with tempfile.TemporaryDirectory() as d:
            ff = _touch(os.path.join(d, 'ffmpeg'))
            probe = _touch(os.path.join(d, 'ffprobe'))
            with mock.patch.object(danmaku.os, 'name', 'posix'):
                self.assertEqual(danmaku._ffprobe_for(ff), probe)


if __name__ == '__main__':
    unittest.main(verbosity=2)
