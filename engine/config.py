"""設定存取：TOML 檔，API key 不進命令列也不進版控。"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "document-translator"
CONFIG_PATH = CONFIG_DIR / "config.toml"

DEFAULTS = {
    "service": "google-free",      # google-free | openai-compatible
    "base_url": "",
    "model": "",
    "target_lang": "zh-TW",
    "lang_label": "台灣繁體中文",
    "rpm": 0,                      # 0 = 不限制（Google 後端自己有保守預設）
    "batch_size": 20,
    "system_prompt": "",
    # 每個 Base URL 各存一把 key（沿用擴充功能的作法）
    "api_keys": {},
    # 每個 Base URL 上次選的模型
    "models": {},
}

LANG_LABELS = {
    "zh-TW": "台灣繁體中文", "zh-CN": "简体中文", "en": "English",
    "ja": "日本語", "ko": "한국어", "fr": "Français", "de": "Deutsch",
    "es": "Español",
}


def normalize_base_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u.endswith("/chat/completions"):
        u = u[: -len("/chat/completions")]
    return u.lower()


def _escape(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def load() -> dict:
    cfg = dict(DEFAULTS)
    cfg["api_keys"] = {}
    cfg["models"] = {}
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("rb") as f:
                data = tomllib.load(f)
            for k, v in data.items():
                if k in ("api_keys", "models") and isinstance(v, dict):
                    cfg[k] = dict(v)
                elif k in DEFAULTS:
                    cfg[k] = v
        except (tomllib.TOMLDecodeError, OSError) as e:
            # 設定壞掉不該讓 app 開不起來
            print(f"[設定] 讀取失敗，改用預設值：{e}")
    return cfg


def save(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lines = ["# Document Translator 設定（含 API key，請勿分享）", ""]
    for k in ("service", "base_url", "model", "target_lang",
              "lang_label", "system_prompt"):
        lines.append(f'{k} = "{_escape(cfg.get(k, ""))}"')
    for k in ("rpm", "batch_size"):
        lines.append(f"{k} = {int(cfg.get(k) or 0)}")
    for section in ("api_keys", "models"):
        d = cfg.get(section) or {}
        if d:
            lines.append("")
            lines.append(f"[{section}]")
            for url, val in d.items():
                lines.append(f'"{_escape(url)}" = "{_escape(val)}"')
    tmp = CONFIG_PATH.with_suffix(".toml.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # 先設權限再就位，避免有短暫的 world-readable 視窗
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_PATH)
    os.chmod(CONFIG_PATH, 0o600)


def backend_config(cfg: dict) -> dict:
    """把設定攤平成 translators.make_backend 要的形狀，並帶入對應的 key。"""
    out = {
        "service": cfg.get("service", "google-free"),
        "base_url": cfg.get("base_url", ""),
        "model": cfg.get("model", ""),
        "target_lang": cfg.get("target_lang", "zh-TW"),
        "lang_label": LANG_LABELS.get(cfg.get("target_lang", "zh-TW"), "台灣繁體中文"),
        "rpm": cfg.get("rpm", 0),
        "system_prompt": cfg.get("system_prompt", ""),
    }
    key_for = (cfg.get("api_keys") or {}).get(normalize_base_url(out["base_url"]), "")
    out["api_key"] = key_for
    return out
