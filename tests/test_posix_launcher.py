"""POSIX launcher (repo-root ``link-downloader``) offline tests.

Stdlib only, no network, no real interpreter needed: a temp fake repo
holds a copy of the launcher plus fake ``.venv-headless`` / custom
interpreters that log argv, cwd and PYTHONPATH to a file.

Covers: executable bit, default interpreter, exact argument forwarding
(including spaces, Unicode, empty and dash-prefixed args), caller cwd
preservation, PYTHONPATH set + preserved, $LINKDL_PYTHON override,
missing / non-executable interpreter -> clear stderr + exit 127, and
exit-code passthrough (exec).

Run (repo root):  python -m unittest tests.test_posix_launcher -v
POSIX only; skipped on Windows.
"""
import os
import stat
import subprocess
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LAUNCHER = os.path.join(_ROOT, 'link-downloader')

_FAKE_PY = b'''\
#!/usr/bin/env python3
import os, sys
log = os.environ["FAKE_LOG"]
parts = [b"cwd", os.getcwd().encode("utf-8"),
         b"pythonpath", os.environ.get("PYTHONPATH", "<unset>").encode("utf-8")]
for a in sys.argv:
    parts += [b"arg", a.encode("utf-8")]
with open(log, "wb") as f:
    f.write(b"\\x00".join(parts) + b"\\x00")
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''


def _parse_log(path):
    with open(path, 'rb') as f:
        data = f.read()
    fields = data.split(b'\x00')
    out = {}
    args_out = []
    i = 0
    while i + 1 < len(fields):
        key, val = fields[i].decode('utf-8'), fields[i + 1].decode('utf-8')
        if key == 'arg':
            args_out.append(val)
        else:
            out[key] = val
        i += 2
    out['args'] = args_out
    return out


def _write_executable(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(content)
    os.chmod(path, 0o755)
    return path


@unittest.skipUnless(os.name == 'posix', 'POSIX launcher only')
class PosixLauncherTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='linkdl-launcher-test-')
        self.addCleanup(self._tmp.cleanup)
        # Repo path deliberately contains spaces and Unicode.
        self.repo = os.path.join(self._tmp.name, 'repo with spaces ünïcode')
        self.caller = os.path.join(self._tmp.name, 'caller dir 呼叫')
        os.makedirs(self.caller)
        with open(_LAUNCHER, 'rb') as f:
            launcher_bytes = f.read()
        self.launcher = _write_executable(
            os.path.join(self.repo, 'link-downloader'), launcher_bytes)
        self.log = os.path.join(self._tmp.name, 'fake.log')
        self.default_py = os.path.join(
            self.repo, '.venv-headless', 'bin', 'python')
        self.custom_py = os.path.join(self._tmp.name, 'custom python', 'python')

    def _run(self, args, env_extra=None, env_remove=(), launcher=None,
             cwd=None, relative=False):
        env = {k: v for k, v in os.environ.items()
               if k not in ('LINKDL_PYTHON', 'PYTHONPATH', 'FAKE_EXIT')}
        env['FAKE_LOG'] = self.log
        for k in env_remove:
            env.pop(k, None)
        if env_extra:
            env.update(env_extra)
        if relative:
            # Invoke via a path relative to the caller cwd.
            target = os.path.relpath(launcher or self.launcher, cwd or self.caller)
        else:
            target = launcher or self.launcher
        return subprocess.run([target, *args], cwd=cwd or self.caller,
                              env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=60)

    # ------------------------------------------------------------ basics
    def test_launcher_is_executable(self):
        mode = stat.S_IMODE(os.stat(_LAUNCHER).st_mode)
        self.assertTrue(mode & stat.S_IXUSR, 'repo launcher must be executable')
        self.assertTrue(os.access(_LAUNCHER, os.X_OK))

    def test_default_interpreter_and_exact_args_and_cwd(self):
        _write_executable(self.default_py, _FAKE_PY)
        args = ['parse', 'https://example.com/a b', 'ünïcode 呼叫 🎬',
                '--output-dir', './relative dir', '', '--', '-dash', 'x\ty']
        proc = self._run(args)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = _parse_log(self.log)
        # Fake interpreter argv[0] is its own path; -m app.cli then args verbatim.
        self.assertEqual(got['args'][1:], ['-m', 'app.cli', *args])
        self.assertEqual(got['cwd'], os.path.realpath(self.caller))
        self.assertEqual(got['pythonpath'], os.path.realpath(self.repo))

    def test_pythonpath_preserved_after_repo(self):
        _write_executable(self.default_py, _FAKE_PY)
        existing = os.pathsep.join(['/extra/one', '/extra/two'])
        proc = self._run([], env_extra={'PYTHONPATH': existing})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = _parse_log(self.log)
        self.assertEqual(got['pythonpath'],
                         os.path.realpath(self.repo) + os.pathsep + existing)

    def test_relative_invocation_from_caller_cwd(self):
        _write_executable(self.default_py, _FAKE_PY)
        proc = self._run(['parse', 'https://example.com/v'], relative=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = _parse_log(self.log)
        self.assertEqual(got['args'][1:], ['-m', 'app.cli', 'parse',
                                            'https://example.com/v'])
        self.assertEqual(got['cwd'], os.path.realpath(self.caller))

    def test_exit_code_passthrough(self):
        _write_executable(self.default_py, _FAKE_PY)
        proc = self._run(['--help'], env_extra={'FAKE_EXIT': '7'})
        self.assertEqual(proc.returncode, 7)

    # ------------------------------------------------------- LINKDL_PYTHON
    def test_custom_linkdl_python_overrides_default(self):
        _write_executable(self.default_py, _FAKE_PY)   # decoy default
        _write_executable(self.custom_py, _FAKE_PY)
        proc = self._run(['parse', 'x'], env_extra={'LINKDL_PYTHON': self.custom_py})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        got = _parse_log(self.log)
        # argv[0] recorded by the fake is the interpreter that actually ran.
        self.assertEqual(got['args'][0], self.custom_py)

    def test_custom_linkdl_python_works_without_default(self):
        _write_executable(self.custom_py, _FAKE_PY)
        proc = self._run(['parse', 'x'], env_extra={'LINKDL_PYTHON': self.custom_py})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(_parse_log(self.log)['args'][1:],
                         ['-m', 'app.cli', 'parse', 'x'])

    # ------------------------------------------------------ missing interp
    def test_missing_default_interpreter_exit_127(self):
        proc = self._run(['parse', 'x'])
        self.assertEqual(proc.returncode, 127)
        err = proc.stderr.decode('utf-8', 'replace')
        self.assertIn('interpreter not found or not executable', err)
        self.assertIn('.venv-headless', err)
        self.assertFalse(os.path.exists(self.log))

    def test_missing_custom_interpreter_exit_127(self):
        missing = os.path.join(self._tmp.name, 'no such python')
        proc = self._run(['parse', 'x'], env_extra={'LINKDL_PYTHON': missing})
        self.assertEqual(proc.returncode, 127)
        err = proc.stderr.decode('utf-8', 'replace')
        self.assertIn(missing, err)
        self.assertIn('LINKDL_PYTHON', err)
        self.assertFalse(os.path.exists(self.log))

    def test_non_executable_interpreter_exit_127(self):
        path = os.path.join(self._tmp.name, 'not-exec-python')
        with open(path, 'wb') as f:
            f.write(_FAKE_PY)
        os.chmod(path, 0o644)
        proc = self._run(['parse', 'x'], env_extra={'LINKDL_PYTHON': path})
        self.assertEqual(proc.returncode, 127)
        self.assertIn('interpreter not found or not executable',
                      proc.stderr.decode('utf-8', 'replace'))
        self.assertFalse(os.path.exists(self.log))


if __name__ == '__main__':
    unittest.main(verbosity=2)
