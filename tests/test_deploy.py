import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import deploy
from ota_update import PROTOCOL


def commit_version(root, version):
    (root/"CMakeLists.txt").write_text(f"project(esp32_fastcam VERSION {version})\n")
    subprocess.run(["git","-C",str(root),"add","CMakeLists.txt"],check=True,capture_output=True)
    subprocess.run(["git","-C",str(root),"commit","-m",version],check=True,capture_output=True)
    return subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True).strip()


def image(version="0.8.21.13"):
    data=bytearray(512)
    data[0]=0xe9
    struct.pack_into("<I",data,32,0xabcd5432)
    data[48:48+len(version)]=version.encode()
    data[80:93]=b"esp32_fastcam"
    data[176:208]=bytes(range(32))
    data[300:300+len(PROTOCOL)]=PROTOCOL.encode()
    return bytes(data)


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for args in (["init","-q"],["config","user.name","Test"],["config","user.email","test@example.invalid"]):
            subprocess.run(["git","-C",str(self.root),*args],check=True,capture_output=True)

    def test_version_tag_overrides_newer_main(self):
        # Arrange - two releases and an origin/main pointing to the newer one.
        a=commit_version(self.root,"0.8.21.13")
        subprocess.run(["git","-C",str(self.root),"tag","v0.8.21.13",a],check=True)
        b=commit_version(self.root,"0.8.21.14")
        subprocess.run(["git","-C",str(self.root),"update-ref","refs/remotes/origin/main",b],check=True)
        # Act
        selected=deploy.resolve_ref(self.root,"0.8.21.13")
        # Assert - old requested release is selected, not newer main.
        self.assertEqual(selected,a)
        self.assertEqual(deploy.resolve_ref(self.root,"0.8.21.14"),b)

    def test_ref_mismatch_never_resolves(self):
        # Arrange
        sha=commit_version(self.root,"0.8.21.14")
        # Act / Assert - explicit mismatched ref and missing default tag fail.
        with self.assertRaisesRegex(ValueError,"requested 0.8.21.13"):
            deploy.resolve_ref(self.root,"0.8.21.13",sha)
        with self.assertRaisesRegex(ValueError,"No matching"):
            deploy.resolve_ref(self.root,"0.8.21.13")

    def test_conflicting_tags_fail(self):
        # Arrange - both tag naming conventions refer to different commits.
        first=commit_version(self.root,"0.8.21.13")
        subprocess.run(["git","-C",str(self.root),"tag","v0.8.21.13",first],check=True)
        second=commit_version(self.root,"0.8.21.14")
        subprocess.run(["git","-C",str(self.root),"tag","0.8.21.13",second],check=True)
        # Act / Assert
        with self.assertRaisesRegex(ValueError,"Conflicting"):
            deploy.resolve_ref(self.root,"0.8.21.13")

    def test_binary_version_rechecked(self):
        # Arrange
        path=self.root/"app.bin"
        path.write_bytes(image())
        # Act / Assert
        self.assertEqual(deploy.verify_image(path,"0.8.21.13")["version"],"0.8.21.13")
        with self.assertRaisesRegex(ValueError,"Nothing flashed"):
            deploy.verify_image(path,"0.8.21.14")

    def test_config_and_token_verified_without_echoing_value(self):
        # Arrange - exact tested profile.
        values=dict(deploy.CONFIG_KEYS,CONFIG_FC_SSID='"network"',CONFIG_FC_LED_TOKEN='"private-token-value"')
        # Act / Assert
        with patch.dict(os.environ,{"FASTCAM_TOKEN":""}):
            deploy.verify_config(values)
            self.assertEqual(deploy.private_token(values),"private-token-value")
            with self.assertRaisesRegex(ValueError,"DVP14"):
                deploy.verify_config(dict(values,CONFIG_FC_UXGA_DVP_DIVIDER="16"))
            with self.assertRaisesRegex(ValueError,"strong"):
                deploy.private_token(dict(values,CONFIG_FC_LED_TOKEN='"1"'))
        with patch.dict(os.environ,{"FASTCAM_TOKEN":"different-private-token"}):
            with self.assertRaisesRegex(ValueError,"does not match"):
                deploy.private_token(values)

    def test_preflight_rejects_camera_busy(self):
        # Arrange
        with patch.object(deploy,"status",return_value={"can_update":True,"camera_busy":True}):
            # Act / Assert
            with self.assertRaisesRegex(ValueError,"busy"):
                deploy.preflight("camera.local","private-token-value")

    def test_reuse_requires_unchanged_manifest_binary_and_config(self):
        # Arrange - retained successful build.
        config=self.root/"sdkconfig"
        values=dict(deploy.CONFIG_KEYS,CONFIG_FC_SSID='"network"',CONFIG_FC_LED_TOKEN='"private-token-value"')
        config.write_text("\n".join(f"{k}={v}" for k,v in values.items()))
        binary=self.root/"build/esp32_fastcam.bin"
        binary.parent.mkdir()
        binary.write_bytes(image())
        meta=deploy.verify_image(binary,"0.8.21.13")
        manifest=dict(meta,profile="dvp14-ota",git_commit="1"*40,config_sha256=hashlib.sha256(config.read_bytes()).hexdigest())
        (self.root/"deployment.json").write_text(json.dumps(manifest))
        # Act / Assert - correct artifact accepted, tampered binary rejected.
        with patch.dict(os.environ,{"FASTCAM_TOKEN":""}):
            self.assertEqual(deploy.read_artifact(self.root,"0.8.21.13"),manifest)
            binary.write_bytes(image()+b"X")
            with self.assertRaisesRegex(ValueError,"changed"):
                deploy.read_artifact(self.root,"0.8.21.13")
            config.write_text(config.read_text()+"\n")
            with self.assertRaisesRegex(ValueError,"sdkconfig has changed"):
                deploy.read_artifact(self.root,"0.8.21.13")

    def test_docker_bootstrap_uses_root_only_to_prepare_sdk(self):
        # Arrange - the normal Nimbus user's UID/GID and private build.
        with patch.object(deploy.os,"getuid",return_value=1000), patch.object(deploy.os,"getgid",return_value=1001):
            # Act - assemble command for a rootful Docker engine.
            cmd=deploy.docker_build_command(self.root,"echo build",False)
        # Assert - bootstrap starts as container root, then gets explicit
        # host identity and the build command (not a root-owned host build).
        self.assertEqual(cmd[:5],["sudo","docker","run","--rm","--user"])
        self.assertEqual(cmd[5],"0:0")
        self.assertEqual(cmd[-3:],["1000","1001","echo build"])
        self.assertEqual(cmd[-4],deploy.SDK_BOOTSTRAP)
        compile(cmd[-4],"<sdk bootstrap>","exec")

    def test_deploy_does_not_accept_root_host_user(self):
        # Arrange / Act / Assert - do not accidentally leave private artifacts owned by root.
        with patch.object(deploy.os,"getuid",return_value=0):
            with self.assertRaisesRegex(ValueError,"normal Nimbus user"):
                deploy.docker_build_command(self.root,"echo build",False)

    def test_list_manifest(self):
        # Arrange
        a=self.root/"retained"
        a.mkdir()
        (a/"deployment.json").write_text(json.dumps({"version":"0.8.21.13","git_commit":"f"*40,"elf_sha256":"a"*64}))
        output=io.StringIO()
        # Act
        with contextlib.redirect_stdout(output):
            deploy.list_versions(self.root,self.root)
        # Assert
        self.assertIn("0.8.21.13",output.getvalue())
        self.assertIn(str(a),output.getvalue())


if __name__=="__main__":
    unittest.main()
