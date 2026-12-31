"""Synthetic native-host environment and permission fixtures; no live launcher."""
import os
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"lib"))
import workspace_pair as pair


CANARIES = ("GH_TOKEN","GITHUB_TOKEN","OPENAI_API_KEY","AZURE_API_KEY",
            "SSH_AUTH_SOCK","GPG_AGENT_INFO","HTTP_PROXY","HTTPS_PROXY",
            "LD_PRELOAD","DYLD_INSERT_LIBRARIES","PYTHONPATH","LC_SECRET",
            "SWITCHBLADE_CONTROL_SOCK","DOTFILES_AUTH_CANARY")


class NativeEnvironment(unittest.TestCase):
    def test_metadata_and_real_synthetic_native_probe(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ,
                {**{key:"fixture-only" for key in CANARIES},
                 "HOME":home,"XDG_CONFIG_HOME":"/not-the-fixture",
                 "PATH":"/not-the-fixture","DISPLAY":":fixture"}):
            p=Path(home).resolve()/"fake-native"
            script="#!/bin/sh\nset -eu\n"
            for key in CANARIES:
                script+=f'test -z "${{{key}+x}}"\n'
            script+='''test "$HOME" = "$SWITCHBLADE_HOME"
test "$HOME" = "$TMPDIR"
test "$XDG_CONFIG_HOME" = "$HOME/config"
test "$XDG_DATA_HOME" = "$HOME/data"
test "$XDG_CACHE_HOME" = "$HOME/cache"
test "$XDG_STATE_HOME" = "$HOME/state"
test "$PATH" = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"
test -z "${DISPLAY+x}"
printf '%s\\n' "$HOME"
'''
            p.write_text(script);p.chmod(0o700)
            for args in (("--version",),("--help",)):
                result=pair.native_probe(p,*args,stdout=subprocess.PIPE)
                scratch=Path(result.stdout.decode().strip())
                self.assertNotEqual(scratch,Path(home).resolve())
                self.assertFalse(scratch.exists())

    def test_legacy_pack_validation_never_executes_host(self):
        with tempfile.TemporaryDirectory() as home:
            root=Path(home).resolve()
            marker=root/"host-called"
            host=root/"fake-host"
            host.write_text("#!/bin/sh\ntouch \""+str(marker)+"\"\n")
            host.chmod(0o700)
            pack=root/"legacy-pack";pack.mkdir(mode=0o700)
            synthetic=b"a"*64
            (pack/"plugin.wasm").write_bytes(b"\0asm"+synthetic)
            (pack/"switchblade.toml").write_text('http = ["http://127.0.0.1:47651"]\n')
            result=subprocess.run([sys.executable,"-I",str(ROOT/"lib/workspace_pair.py"),
                                   "--validate",str(host),str(pack)],capture_output=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn(b"Resident transport held",result.stderr)
            self.assertNotIn(synthetic,result.stdout+result.stderr)
            self.assertFalse(marker.exists())
            with self.assertRaises(RuntimeError): pair.validate_host(host,pack)
            with self.assertRaises(RuntimeError): pair.native_probe(host,"ext","validate",pack)
            self.assertFalse(marker.exists())
            self.assertEqual((pack/"plugin.wasm").read_bytes(),b"\0asm"+synthetic)

    def test_gui_least_privilege_context(self):
        with patch.dict(os.environ,{**{key:"fixture-only" for key in CANARIES},
                        "DISPLAY":":fixture","XDG_RUNTIME_DIR":"/fixture-runtime",
                        "SWITCHBLADE_HOME":"/fixture/launcher","PATH":"/bad-path"}):
            env=pair.native_env("/fixture",gui=True)
            self.assertEqual(env["HOME"],"/fixture")
            self.assertEqual(env["DISPLAY"],":fixture")
            self.assertEqual(env["XDG_RUNTIME_DIR"],"/fixture-runtime")
            self.assertEqual(env["SWITCHBLADE_HOME"],"/fixture/launcher")
            self.assertEqual(env["PATH"],pair.SYSTEM_PATH)
            for key in CANARIES:
                self.assertNotIn(key,env)

    def key_helper(self, mode, path):
        return subprocess.run([sys.executable,"-I",str(ROOT/"lib/workspace-private-key.py"),mode,str(path)],
                              capture_output=True,check=False)

    def test_legacy_key_access_refuses_before_any_read_or_creation(self):
        with tempfile.TemporaryDirectory() as home:
            root=Path(home).resolve()/"state";root.mkdir(mode=0o700)
            key=root/"key"
            for mode in ("--create","--read"):
                result=self.key_helper(mode,key)
                self.assertNotEqual(result.returncode,0)
                self.assertEqual(result.stdout,b"")
                self.assertFalse(key.exists())
            fixture=b"a"*64
            key.write_bytes(fixture);key.chmod(0o600)
            original=key.stat()
            for mode in ("--read","--create"):
                result=self.key_helper(mode,key)
                self.assertNotEqual(result.returncode,0)
                self.assertEqual(result.stdout,b"")
                self.assertNotIn(fixture,result.stderr)
                self.assertEqual(key.stat().st_mtime_ns,original.st_mtime_ns)
                self.assertEqual(key.stat().st_ctime_ns,original.st_ctime_ns)
            self.assertEqual(key.read_bytes(),fixture)
            # Legacy sourceable shell API clears inherited values without
            # examining the file or returning a bearer.
            helper=ROOT/"lib/workspace-key.zsh"
            result=subprocess.run(["zsh","-f","-c",
                'source "$1"; export secret=fixture-inherited; '
                'if workspace_key "$2"; then exit 99; fi; [[ -z ${secret+x} ]]',
                "fixture",str(helper),str(key)],capture_output=True)
            self.assertEqual(result.returncode,0)
            self.assertEqual(result.stdout,b"")
            self.assertNotIn(fixture,result.stderr)
            self.assertEqual(key.read_bytes(),fixture)

    def test_darwin_diagnostic_guard_failures_never_visit_supplied_path(self):
        spec=importlib.util.spec_from_file_location("held_key_metadata",ROOT/"lib/workspace-private-key.py")
        helper=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        for set_status,readback in ((-1,1),(0,-1),(0,0),(0,2)):
            with self.subTest(set_status=set_status,readback=readback):
                lib=Mock()
                lib.setiopolicy_np.return_value=set_status
                lib.getiopolicy_np.return_value=readback
                with patch("ctypes.CDLL",return_value=lib), patch.object(helper.sys,"platform","darwin"), \
                     patch.object(helper.sys,"argv",["helper","--metadata","/synthetic/state/key"]), \
                     patch.object(helper.private,"directory") as directory:
                    with self.assertRaises(ValueError): helper.main()
                    directory.assert_not_called()
                    lib.setiopolicy_np.assert_called_once_with(3,0,1)
                    if set_status:
                        lib.getiopolicy_np.assert_not_called()
                    else:
                        lib.getiopolicy_np.assert_called_once_with(3,0)

    def test_key_metadata_only_refuses_nonprivate_parent_and_file(self):
        with tempfile.TemporaryDirectory() as home:
            root=Path(home).resolve()/"state";root.mkdir(mode=0o700)
            key=root/"key"
            self.assertNotEqual(self.key_helper("--metadata",key).returncode,0)
            key.write_bytes(b"a"*64);key.chmod(0o600)
            directory=self.key_helper("--directory",root)
            self.assertEqual(directory.returncode,0)
            self.assertEqual(directory.stdout,b"")
            result=self.key_helper("--metadata",key)
            self.assertEqual(result.returncode,0)
            self.assertEqual(result.stdout,b"")
            key.chmod(0o644)
            self.assertNotEqual(self.key_helper("--metadata",key).returncode,0)
            key.chmod(0o600)
            alias=root/"alias"
            os.link(key,alias)
            self.assertNotEqual(self.key_helper("--metadata",key).returncode,0)
            alias.unlink()
            moved=root/"moved";key.rename(moved);key.symlink_to(moved)
            self.assertNotEqual(self.key_helper("--metadata",key).returncode,0)
            key.unlink();moved.rename(key)
            self.assertEqual(self.key_helper("--metadata",key).returncode,0)
            root.chmod(0o755)
            self.assertNotEqual(self.key_helper("--metadata",key).returncode,0)
            self.assertNotEqual(self.key_helper("--directory",root).returncode,0)

    def test_pairing_refuses_before_any_private_publication(self):
        with tempfile.TemporaryDirectory() as home:
            root=Path(home).resolve()
            pack=root/"pack";pack.mkdir(mode=0o700)
            template=root/"unpaired.wasm"
            fixture=b"a"*64
            marker=b"DOTFILES_LOCAL_KEY_V1".ljust(64,b"~")
            template.write_bytes(b"\0asm"+marker);template.chmod(0o600)
            cmd=[sys.executable,"-I",str(ROOT/"lib/workspace-private-key.py"),"--pair",str(template),str(pack)]
            r=subprocess.run(cmd,input=fixture,capture_output=True)
            self.assertNotEqual(r.returncode,0)
            self.assertNotIn(fixture,r.stdout+r.stderr)
            paired=pack/"plugin.wasm"
            self.assertFalse(paired.exists())
            self.assertEqual(template.read_bytes(),b"\0asm"+marker)
            paired.symlink_to(template)
            r=subprocess.run(cmd,input=fixture,capture_output=True)
            self.assertNotEqual(r.returncode,0)
            self.assertTrue(paired.is_symlink())
            self.assertEqual(template.read_bytes(),b"\0asm"+marker)

    @unittest.skipUnless(sys.platform=="darwin","requires native Darwin ACL")
    def test_darwin_allow_acl_held_before_key_bytes_and_plugin_publish(self):
        with tempfile.TemporaryDirectory() as home:
            state=Path(home).resolve()/"state";state.mkdir(mode=0o700)
            key=state/"key"
            pack=Path(home).resolve()/"dotfiles";pack.mkdir(mode=0o700)
            for name in pair.names:
                f=pack/name;f.write_bytes(b"synthetic");f.chmod(0o600)
            def acl(path,rule):
                subprocess.run(["/bin/chmod","+a",rule,str(path)],check=True)
            def strip(path):
                subprocess.run(["/bin/chmod","-N",str(path)],check=True)
            try:
                key.write_bytes(b"a"*64);key.chmod(0o600)
                acl(state,"everyone allow list")
                r=self.key_helper("--metadata",key)
                self.assertNotEqual(r.returncode,0);self.assertEqual(r.stdout,b"")
                self.assertNotEqual(self.key_helper("--directory",state).returncode,0)
                strip(state)
                self.assertEqual(self.key_helper("--metadata",key).returncode,0)
                acl(key,"everyone allow read")
                self.assertEqual(key.stat().st_mode & 0o777,0o600)
                r=self.key_helper("--metadata",key)
                self.assertNotEqual(r.returncode,0);self.assertEqual(r.stdout,b"")
                strip(key)
                self.assertEqual(self.key_helper("--metadata",key).returncode,0)
                for mode in ("--read","--create"):
                    r=self.key_helper(mode,key)
                    self.assertNotEqual(r.returncode,0);self.assertEqual(r.stdout,b"")
                acl(pack,"everyone allow list")
                with self.assertRaises(ValueError): pair.plugin(pack)
                strip(pack)
                acl(pack/"plugin.wasm","everyone allow read")
                with self.assertRaises(ValueError): pair.plugin(pack)
            finally:
                for path in (key,state,pack/"plugin.wasm",pack):
                    if path.exists(): strip(path)

    def test_paired_plugin_never_allows_group_or_other_access(self):
        with tempfile.TemporaryDirectory() as home:
            p=Path(home).resolve()/"dotfiles";p.mkdir(mode=0o700)
            for name in pair.names:
                f=p/name;f.write_bytes(b"synthetic");f.chmod(0o600)
            pair.plugin(p)
            p.chmod(0o755)
            with self.assertRaises(RuntimeError): pair.plugin(p)
            p.chmod(0o700)
            for name in pair.names:
                f=p/name;f.chmod(0o644)
                with self.assertRaises(RuntimeError): pair.plugin(p)
                f.chmod(0o600)
            pair.plugin(p)


if __name__=="__main__":
    unittest.main()
