#!/usr/bin/env python3
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
sys.path.insert(0, SCRIPTS_DIR)

from encrypt_page import encrypt_file, validate_password  # noqa: E402
from sync import sync_repo  # noqa: E402


class EncryptAndSyncTests(unittest.TestCase):
    def test_password_validation_rejects_weak_and_accepts_strong(self):
        weak_cases = ["1234567", "12345678", "password", "abcdefgh", "aaaa1111"]
        for pw in weak_cases:
            with self.subTest(weak_password=pw):
                with self.assertRaises(ValueError):
                    validate_password(pw)

        strong_cases = ["coffee-train-94-cloud", "Abcdef12", "MySecret!2026"]
        for pw in strong_cases:
            with self.subTest(strong_password=pw):
                validate_password(pw)

    def test_encrypt_html_roundtrip_via_webcrypto_and_no_plaintext_leak(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, "src.html")
            tgt = os.path.join(tmpdir, "out.html")
            secret_marker = "SECRET_SPEECH_TOKEN_中文测试_</script>"
            original_html = f"<!DOCTYPE html><html><body><p>{secret_marker}</p></body></html>"
            with open(src, "w", encoding="utf-8") as f:
                f.write(original_html)

            password = "coffee-train-94-cloud"
            encrypt_file(
                src_path=src,
                tgt_path=tgt,
                password=password,
                title="个人与组织介绍",
                iterations=10_000,
            )

            with open(tgt, "r", encoding="utf-8") as f:
                out_html = f.read()

            self.assertNotIn(secret_marker, out_html)
            self.assertIn("个人与组织介绍", out_html)

            match = re.search(
                r'<script id="encrypted-payload" type="application/json">(.*?)</script>\s*<script>(.*?)</script>',
                out_html,
                re.S,
            )
            self.assertIsNotNone(match)
            payload_json = match.group(1).replace("<\\/", "</")
            shell_js = match.group(2)
            js_file = os.path.join(tmpdir, "shell.js")
            with open(js_file, "w", encoding="utf-8") as f:
                f.write(shell_js)
            subprocess.run(["node", "--check", js_file], check=True)
            payload = json.loads(payload_json)
            self.assertEqual(len(payload["payloadHash"]), 64)

            node_script = """
const fs = require('fs');
const { webcrypto } = require('crypto');
const payload = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'));
const password = process.argv[2];

function decodeBase64(b64) {
  const clean = b64.replace(/\\s+/g, '');
  const chunkChars = 3 * 1024 * 1024;
  const padding = clean.endsWith('==') ? 2 : (clean.endsWith('=') ? 1 : 0);
  const totalBytes = Math.floor((clean.length * 3) / 4) - padding;
  const out = new Uint8Array(totalBytes);
  let writeOffset = 0;
  for (let i = 0; i < clean.length; i += chunkChars) {
    const bin = atob(clean.slice(i, i + chunkChars));
    for (let j = 0; j < bin.length; j++) {
      out[writeOffset++] = bin.charCodeAt(j);
    }
  }
  return out;
}

(async () => {
  const enc = new TextEncoder();
  const baseKey = await webcrypto.subtle.importKey('raw', enc.encode(password), 'PBKDF2', false, ['deriveKey']);
  const aesKey = await webcrypto.subtle.deriveKey(
    { name: 'PBKDF2', salt: decodeBase64(payload.salt), iterations: payload.iterations, hash: 'SHA-256' },
    baseKey,
    { name: 'AES-GCM', length: 256 },
    false,
    ['decrypt']
  );
  const plainBuf = await webcrypto.subtle.decrypt(
    { name: 'AES-GCM', iv: decodeBase64(payload.iv) },
    aesKey,
    decodeBase64(payload.ciphertext)
  );
  process.stdout.write(new TextDecoder('utf-8', { fatal: true }).decode(plainBuf));
})();
"""
            payload_file = os.path.join(tmpdir, "payload.json")
            with open(payload_file, "w", encoding="utf-8") as f:
                json.dump(payload, f)

            res = subprocess.run(
                ["node", "-e", node_script, payload_file, password],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(res.stdout, original_html)

            wrong_res = subprocess.run(
                ["node", "-e", node_script, payload_file, "wrong-pass-123"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(wrong_res.returncode, 0)

    def test_sync_repo_incremental_encrypted_and_hash_invalidation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_root = os.path.join(tmpdir, "sources")
            repo_dir = os.path.join(tmpdir, "repo")
            os.makedirs(src_root)
            os.makedirs(repo_dir)

            plain_src = os.path.join(src_root, "plain.html")
            secret_src = os.path.join(src_root, "secret.html")
            with open(plain_src, "w", encoding="utf-8") as f:
                f.write("<html>plain v1</html>")
            with open(secret_src, "w", encoding="utf-8") as f:
                f.write("<html>secret v1</html>")

            with open(os.path.join(repo_dir, "sync-map.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "source_root": src_root,
                        "mappings": [
                            {
                                "course": "英语",
                                "title": "普通页",
                                "source": "plain.html",
                                "target": "courses/english/plain.html",
                            }
                        ],
                    },
                    f,
                )

            with open(os.path.join(repo_dir, "sync-map.local.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "mappings": [
                            {
                                "course": "英语",
                                "title": "个人与组织介绍",
                                "source": "secret.html",
                                "target": "courses/english/personal-org-intro.html",
                                "encrypted": True,
                            }
                        ]
                    },
                    f,
                )

            prompt_calls = []

            def pw_provider():
                prompt_calls.append(1)
                return "coffee-train-94-cloud"

            changed, missing = sync_repo(repo_dir, check_only=True)
            self.assertEqual((changed, missing), (2, 0))
            self.assertEqual(len(prompt_calls), 0)

            changed, missing = sync_repo(repo_dir, check_only=False, password_provider=pw_provider)
            self.assertEqual((changed, missing), (2, 0))
            self.assertEqual(len(prompt_calls), 1)

            tgt_secret = os.path.join(repo_dir, "courses/english/personal-org-intro.html")
            with open(tgt_secret, "r", encoding="utf-8") as f:
                first_out = f.read()

            # 未修改源文件再次同步：不应触发密码输入，也不应重写密文
            changed2, missing2 = sync_repo(repo_dir, check_only=False, password_provider=pw_provider)
            self.assertEqual((changed2, missing2), (0, 0))
            self.assertEqual(len(prompt_calls), 1)
            with open(tgt_secret, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), first_out)

            # 修改源文件后同步：应重新加密并产生不同的 payloadHash
            with open(secret_src, "w", encoding="utf-8") as f:
                f.write("<html>secret v2</html>")
            changed3, missing3 = sync_repo(repo_dir, check_only=True)
            self.assertEqual((changed3, missing3), (1, 0))

            changed4, missing4 = sync_repo(repo_dir, check_only=False, password_provider=pw_provider)
            self.assertEqual((changed4, missing4), (1, 0))
            self.assertEqual(len(prompt_calls), 2)
            with open(tgt_secret, "r", encoding="utf-8") as f:
                second_out = f.read()
            self.assertNotEqual(first_out, second_out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
