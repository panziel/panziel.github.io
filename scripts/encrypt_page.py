#!/usr/bin/env python3
"""
单文件 HTML 静态加密工具：使用 PBKDF2-HMAC-SHA256 + AES-256-GCM 加密本地 HTML，
生成仅含密文与浏览器端原生 Web Crypto 解密外壳的静态页面。
"""

import argparse
import base64
import getpass
import hashlib
import html
import json
import os
import sys

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

DEFAULT_ITERATIONS = 1_500_000
WEAK_PASSWORDS = frozenset({
    "password",
    "12345678",
    "123456789",
    "1234567890",
    "qwertyui",
    "qwerty123",
    "admin123",
    "iloveyou",
    "abcdefgh",
    "87654321",
})

SHELL_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="color-scheme" content="light">
  <meta name="robots" content="noindex, nofollow">
  <title>__TITLE__</title>
  <style>
    :root {
      --bg: #f7f6f2;
      --paper: #ffffff;
      --ink: #1a1918;
      --muted: #73706b;
      --line: #e3dfd7;
      --red: #94070a;
      --red-hover: #730508;
      --serif: "Songti SC", "Noto Serif CJK SC", STSong, Georgia, serif;
      --sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
      --radius: 8px;
    }

    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }

    body {
      background-color: var(--bg);
      color: var(--ink);
      font-family: var(--sans);
      font-size: 15px;
      line-height: 1.6;
      -webkit-font-smoothing: antialiased;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }

    a {
      color: var(--muted);
      text-decoration: none;
    }

    a:hover {
      color: var(--ink);
    }

    .container {
      max-width: 760px;
      margin: 0 auto;
      padding: 0 24px;
      width: 100%;
    }

    header.site-nav {
      background-color: var(--paper);
      border-bottom: 1px solid var(--line);
      padding: 16px 0;
    }

    .breadcrumbs {
      display: flex;
      align-items: center;
      gap: 8px;
      font-size: 13.5px;
      color: var(--muted);
    }

    .breadcrumbs .sep {
      color: var(--line);
      font-size: 11px;
    }

    .breadcrumbs .current {
      color: var(--ink);
      font-weight: 600;
    }

    main.container {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      padding-top: 32px;
      padding-bottom: 48px;
    }

    .unlock-card {
      width: 100%;
      max-width: 440px;
      background: var(--paper);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      padding: 28px 24px;
    }

    .unlock-title {
      font-family: var(--serif);
      font-size: 20px;
      font-weight: 700;
      margin-bottom: 8px;
    }

    .unlock-desc {
      font-size: 14px;
      color: var(--muted);
      margin-bottom: 20px;
    }

    .checking-hint {
      font-size: 14px;
      color: var(--muted);
      padding: 8px 0;
    }

    body[data-state="checking"] #unlock-form {
      display: none;
    }

    body[data-state="locked"] #checking-box {
      display: none;
    }

    .field-label {
      display: block;
      font-size: 13px;
      font-weight: 600;
      margin-bottom: 8px;
    }

    .password-input {
      width: 100%;
      padding: 10px 12px;
      font-size: 15px;
      font-family: var(--sans);
      color: var(--ink);
      background: var(--bg);
      border: 1px solid var(--line);
      border-radius: 6px;
      outline: none;
      transition: border-color 0.15s ease;
    }

    .password-input:focus {
      border-color: var(--ink);
      background: var(--paper);
    }

    .remember-row {
      display: flex;
      align-items: center;
      gap: 8px;
      margin-top: 14px;
      font-size: 13.5px;
      color: var(--muted);
      cursor: pointer;
      user-select: none;
    }

    .remember-row input {
      width: 15px;
      height: 15px;
      accent-color: var(--red);
      cursor: pointer;
    }

    .unlock-btn {
      width: 100%;
      margin-top: 18px;
      padding: 10px 16px;
      font-size: 15px;
      font-weight: 600;
      font-family: var(--sans);
      color: #ffffff;
      background: var(--red);
      border: none;
      border-radius: 6px;
      cursor: pointer;
      transition: background-color 0.15s ease;
    }

    .unlock-btn:hover:not(:disabled) {
      background: var(--red-hover);
    }

    .unlock-btn:disabled {
      opacity: 0.65;
      cursor: wait;
    }

    .error-msg {
      margin-top: 12px;
      min-height: 20px;
      font-size: 13.5px;
      color: var(--red);
    }

    .visually-hidden {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip: rect(0 0 0 0);
      white-space: nowrap;
    }
  </style>
</head>
<body data-state="checking">

  <header class="site-nav">
    <div class="container">
      <div class="breadcrumbs">
        <a href="../../">首页</a>
        <span class="sep">/</span>
        <a href="__BACK_HREF__">__BACK_LABEL__</a>
        <span class="sep">/</span>
        <span class="current">__TITLE__</span>
      </div>
    </div>
  </header>

  <main class="container">
    <section class="unlock-card" aria-labelledby="unlock-heading">
      <h1 class="unlock-title" id="unlock-heading">__TITLE__</h1>
      <div id="checking-box" class="checking-hint">正在检查本机解锁状态…</div>

      <form id="unlock-form" novalidate>
        <p class="unlock-desc">该页面已加密，请输入口令查看。</p>
        <input class="visually-hidden" type="text" name="username" autocomplete="username" value="__DOC_ID__" readonly tabindex="-1">
        <label class="field-label" for="password-input">访问口令</label>
        <input id="password-input" class="password-input" type="password" name="password" autocomplete="current-password" required placeholder="请输入口令">
        <label class="remember-row">
          <input id="remember-checkbox" type="checkbox" checked>
          <span>在此设备记住解锁状态（内容更新后需重新输入）</span>
        </label>
        <button id="unlock-btn" class="unlock-btn" type="submit">解锁查看</button>
        <p id="error-msg" class="error-msg" role="alert" aria-live="polite"></p>
      </form>
    </section>
  </main>

  <script id="encrypted-payload" type="application/json">__PAYLOAD_JSON__</script>
  <script>
    (function () {
      const DB_NAME = "panziel-encrypted-pages";
      const DB_VERSION = 1;
      const STORE_NAME = "keys";
      const payloadEl = document.getElementById("encrypted-payload");
      const payload = JSON.parse(payloadEl.textContent);
      const form = document.getElementById("unlock-form");
      const passwordInput = document.getElementById("password-input");
      const rememberCheckbox = document.getElementById("remember-checkbox");
      const unlockBtn = document.getElementById("unlock-btn");
      const errorMsg = document.getElementById("error-msg");

      function setLockedState(message) {
        document.body.setAttribute("data-state", "locked");
        errorMsg.textContent = message || "";
        passwordInput.focus();
      }

      // 3 MiB 对齐分片解码，避免 30MB+ Base64 单次 atob 造成内存峰值过高
      function decodeBase64(b64) {
        const clean = b64.replace(/\\s+/g, "");
        const chunkChars = 3 * 1024 * 1024;
        const padding = clean.endsWith("==") ? 2 : (clean.endsWith("=") ? 1 : 0);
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

      function openKeyDb() {
        return new Promise(function (resolve, reject) {
          if (!("indexedDB" in window)) {
            reject(new Error("IndexedDB unavailable"));
            return;
          }
          const req = indexedDB.open(DB_NAME, DB_VERSION);
          req.onupgradeneeded = function () {
            const db = req.result;
            if (!db.objectStoreNames.contains(STORE_NAME)) {
              db.createObjectStore(STORE_NAME, { keyPath: "docId" });
            }
          };
          req.onsuccess = function () { resolve(req.result); };
          req.onerror = function () { reject(req.error); };
        });
      }

      async function getStoredKey(docId) {
        try {
          const db = await openKeyDb();
          return await new Promise(function (resolve) {
            const tx = db.transaction(STORE_NAME, "readonly");
            const req = tx.objectStore(STORE_NAME).get(docId);
            req.onsuccess = function () { resolve(req.result || null); };
            req.onerror = function () { resolve(null); };
          });
        } catch (err) {
          console.warn("[encrypted-page] 读取本地缓存失败", err);
          return null;
        }
      }

      async function putStoredKey(record) {
        try {
          const db = await openKeyDb();
          await new Promise(function (resolve) {
            const tx = db.transaction(STORE_NAME, "readwrite");
            tx.objectStore(STORE_NAME).put(record);
            tx.oncomplete = function () { resolve(); };
            tx.onerror = function () { resolve(); };
          });
        } catch (err) {
          console.warn("[encrypted-page] 写入本地缓存失败", err);
        }
      }

      async function deleteStoredKey(docId) {
        try {
          const db = await openKeyDb();
          await new Promise(function (resolve) {
            const tx = db.transaction(STORE_NAME, "readwrite");
            tx.objectStore(STORE_NAME).delete(docId);
            tx.oncomplete = function () { resolve(); };
            tx.onerror = function () { resolve(); };
          });
        } catch (err) {
          console.warn("[encrypted-page] 清除本地缓存失败", err);
        }
      }

      async function deriveAesKey(password, saltBytes, iterations) {
        const enc = new TextEncoder();
        const baseKey = await crypto.subtle.importKey(
          "raw",
          enc.encode(password),
          "PBKDF2",
          false,
          ["deriveKey"]
        );
        return crypto.subtle.deriveKey(
          {
            name: "PBKDF2",
            salt: saltBytes,
            iterations: iterations,
            hash: "SHA-256"
          },
          baseKey,
          { name: "AES-GCM", length: 256 },
          false,
          ["decrypt"]
        );
      }

      async function decryptWithKey(aesKey) {
        const iv = decodeBase64(payload.iv);
        const ciphertext = decodeBase64(payload.ciphertext);
        const plainBuf = await crypto.subtle.decrypt(
          { name: "AES-GCM", iv: iv },
          aesKey,
          ciphertext
        );
        return new TextDecoder("utf-8", { fatal: true }).decode(plainBuf);
      }

      function renderPlaintext(htmlText) {
        document.open();
        document.write(htmlText);
        document.close();
      }

      async function tryAutoUnlock() {
        if (!window.crypto || !window.crypto.subtle) {
          setLockedState("当前环境不支持 Web Crypto（请通过 https:// 或 http://localhost 打开）。");
          return;
        }

        if (location.hash === "#lock") {
          await deleteStoredKey(payload.docId);
          history.replaceState(null, "", location.pathname + location.search);
          setLockedState("已清除本机解锁状态，请重新输入口令。");
          return;
        }

        const cached = await getStoredKey(payload.docId);
        if (!cached) {
          setLockedState("");
          return;
        }

        if (cached.payloadHash !== payload.payloadHash || !cached.cryptoKey) {
          await deleteStoredKey(payload.docId);
          setLockedState("内容已更新，请重新输入口令。");
          return;
        }

        try {
          const htmlText = await decryptWithKey(cached.cryptoKey);
          renderPlaintext(htmlText);
        } catch (err) {
          console.warn("[encrypted-page] 本地缓存密钥解密失败", err);
          await deleteStoredKey(payload.docId);
          setLockedState("解锁缓存已失效，请重新输入口令。");
        }
      }

      form.addEventListener("submit", function (event) {
        event.preventDefault();
        if (!window.crypto || !window.crypto.subtle) {
          errorMsg.textContent = "当前环境不支持 Web Crypto（请通过 https:// 或 http://localhost 打开）。";
          return;
        }

        const password = passwordInput.value;
        if (!password) {
          errorMsg.textContent = "请输入口令。";
          passwordInput.focus();
          return;
        }

        errorMsg.textContent = "";
        unlockBtn.disabled = true;
        unlockBtn.textContent = "正在解密…";

        // 让浏览器先渲染禁用态文案再执行 PBKDF2 计算
        setTimeout(async function () {
          try {
            const saltBytes = decodeBase64(payload.salt);
            const aesKey = await deriveAesKey(password, saltBytes, payload.iterations);
            const htmlText = await decryptWithKey(aesKey);
            passwordInput.value = "";
            if (rememberCheckbox.checked) {
              await putStoredKey({
                docId: payload.docId,
                payloadHash: payload.payloadHash,
                cryptoKey: aesKey
              });
            } else {
              await deleteStoredKey(payload.docId);
            }
            renderPlaintext(htmlText);
          } catch (err) {
            console.warn("[encrypted-page] 口令解密失败", err);
            unlockBtn.disabled = false;
            unlockBtn.textContent = "解锁查看";
            errorMsg.textContent = "口令错误，请重试。";
            passwordInput.select();
            passwordInput.focus();
          }
        }, 16);
      });

      tryAutoUnlock();
    })();
  </script>
</body>
</html>
"""


def validate_password(password: str) -> None:
    """校验口令复杂度，确保单台普通电脑在 3 个月内无法离线暴力破解。"""
    if len(password) < 8:
        raise ValueError("口令长度至少需要 8 个字符。")
    if password.isdigit():
        raise ValueError("不能使用纯数字口令，单机可被快速穷举。")
    if password.lower() in WEAK_PASSWORDS:
        raise ValueError("口令过于常见，请更换。")
    if len(set(password)) < 4:
        raise ValueError("口令字符重复度过高，请至少包含 4 种不同字符。")

    has_lower = any("a" <= c <= "z" for c in password)
    has_upper = any("A" <= c <= "Z" for c in password)
    has_digit = any("0" <= c <= "9" for c in password)
    has_other = any(not (("a" <= c <= "z") or ("A" <= c <= "Z") or ("0" <= c <= "9")) for c in password)
    class_count = sum([has_lower, has_upper, has_digit, has_other])
    if len(password) < 10 and class_count < 2:
        raise ValueError("长度不足 10 位时，需至少包含大小写字母、数字或符号中的两类。")


def prompt_password(prompt_label: str = "请输入加密口令: ", confirm: bool = True) -> str:
    """从终端隐式读取并校验口令，不留存历史记录。"""
    while True:
        password = getpass.getpass(prompt_label)
        try:
            validate_password(password)
        except ValueError as err:
            print(f"口令不符合要求：{err}")
            continue
        if confirm:
            again = getpass.getpass("请再次输入确认口令: ")
            if password != again:
                print("两次输入不一致，请重新输入。")
                continue
        return password


def encrypt_bytes(plaintext: bytes, password: str, iterations: int = DEFAULT_ITERATIONS) -> dict:
    """使用 PBKDF2-HMAC-SHA256 与 AES-256-GCM 加密字节流。"""
    validate_password(password)
    salt = os.urandom(16)
    iv = os.urandom(12)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    key = kdf.derive(password.encode("utf-8"))
    ciphertext = AESGCM(key).encrypt(iv, plaintext, None)
    # 仅基于公开密文数据计算指纹，用于检测内容更新并使旧浏览器缓存失效，不泄露明文信息
    payload_hash = hashlib.sha256(salt + iv + ciphertext).hexdigest()
    return {
        "iterations": iterations,
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        "payloadHash": payload_hash,
    }


def build_doc_id(target_rel_path: str) -> str:
    """依据目标相对路径生成稳定文档标识，用于隔离不同加密页的 IndexedDB 缓存。"""
    normalized = target_rel_path.replace("\\", "/").lstrip("./")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def render_encrypted_html(
    payload: dict,
    doc_id: str,
    title: str,
    back_href: str = "./",
    back_label: str = "英语",
) -> str:
    """将加密载荷注入单文件解锁外壳模板。"""
    full_payload = {
        "docId": doc_id,
        **payload,
    }
    payload_json = json.dumps(full_payload, ensure_ascii=True, separators=(",", ":")).replace("</", "<\\/")
    return (
        SHELL_TEMPLATE.replace("__TITLE__", html.escape(title, quote=True))
        .replace("__DOC_ID__", html.escape(doc_id, quote=True))
        .replace("__BACK_HREF__", html.escape(back_href, quote=True))
        .replace("__BACK_LABEL__", html.escape(back_label, quote=True))
        .replace("__PAYLOAD_JSON__", payload_json)
    )


def encrypt_file(
    src_path: str,
    tgt_path: str,
    password: str,
    title: str,
    doc_id: str | None = None,
    back_href: str = "./",
    back_label: str = "英语",
    iterations: int = DEFAULT_ITERATIONS,
) -> dict:
    """读取明文 HTML 文件并写入单文件加密 HTML。"""
    with open(src_path, "rb") as f:
        plaintext = f.read()

    resolved_doc_id = doc_id or build_doc_id(tgt_path)
    payload = encrypt_bytes(plaintext, password, iterations=iterations)
    output_html = render_encrypted_html(
        payload=payload,
        doc_id=resolved_doc_id,
        title=title,
        back_href=back_href,
        back_label=back_label,
    )

    os.makedirs(os.path.dirname(os.path.abspath(tgt_path)), exist_ok=True)
    with open(tgt_path, "w", encoding="utf-8") as f:
        f.write(output_html)
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="加密单个静态 HTML 文件用于 GitHub Pages 托管")
    parser.add_argument("source", help="本地明文 HTML 文件路径")
    parser.add_argument("target", help="仓库内输出的加密 HTML 文件路径")
    parser.add_argument("--title", default="加密内容", help="解锁界面显示的脱敏标题")
    parser.add_argument("--doc-id", default=None, help="自定义缓存标识（默认按目标路径生成）")
    parser.add_argument("--back-href", default="./", help="面包屑返回链接")
    parser.add_argument("--back-label", default="英语", help="面包屑返回名称")
    parser.add_argument("--iterations", type=int, default=DEFAULT_ITERATIONS, help="PBKDF2 迭代次数")
    args = parser.parse_args()

    if not os.path.exists(args.source):
        print(f"错误：找不到源文件 {args.source}", file=sys.stderr)
        sys.exit(1)

    password = prompt_password()
    payload = encrypt_file(
        src_path=args.source,
        tgt_path=args.target,
        password=password,
        title=args.title,
        doc_id=args.doc_id,
        back_href=args.back_href,
        back_label=args.back_label,
        iterations=args.iterations,
    )
    print(f"加密完成 -> {args.target} (payloadHash={payload['payloadHash'][:12]}...)")


if __name__ == "__main__":
    main()
