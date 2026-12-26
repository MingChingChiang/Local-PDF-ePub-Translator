"""設定存取：TOML 檔，API key 不進命令列也不進版控。"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

# app 專屬資料夾（macOS 慣例位置）。不放在 .app 裡面：每次更新重裝都會被覆蓋，
# 而且改動已簽署的 .app 會讓簽章失效。測試用 DT_CONFIG_DIR 指到暫存目錄。
CONFIG_DIR = Path(os.environ.get("DT_CONFIG_DIR")
                  or Path.home() / "Library" / "Application Support" / "Document Translator")
CONFIG_PATH = CONFIG_DIR / "config.toml"
# 舊版位置：只在 app 啟動時搬一次（migrate_legacy），load() 不碰它
LEGACY_DIR = Path.home() / ".config" / "document-translator"

# 被限流時依序等待的分鐘數。服務沒說要等多久時才用這組（有 Retry-After 就照服務的）
DEFAULT_WAITS_MIN = [1, 2, 5, 10]
WAITS_MAX_STEPS = 8
WAITS_MAX_MIN = 60

DEFAULTS = {
    "service": "google-free",      # google-free | openai-compatible
    "base_url": "",
    "model": "",
    "target_lang": "zh-TW",
    "lang_label": "台灣繁體中文",
    "output_mode": "bilingual",    # bilingual | translated
    "rpm": 0,                      # 0 = 不限制（Google 後端自己有保守預設）
    "batch_size": 20,
    "system_prompt": "",
    "rate_limit_waits": list(DEFAULT_WAITS_MIN),
    # 每個 Base URL 各存一把 key（沿用擴充功能的作法）
    "api_keys": {},
    # 每個 Base URL 上次選的模型
    "models": {},
}

# 不提供簡體中文（使用者不需要；PDF 的 Iansui 字型也只適用繁體）
LANG_LABELS = {
    "zh-TW": "台灣繁體中文", "en": "English",
    "ja": "日本語", "ko": "한국어", "fr": "Français", "de": "Deutsch",
    "es": "Español",
}


def normalize_base_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u.endswith("/chat/completions"):
        u = u[: -len("/chat/completions")]
    return u.lower()


def parse_waits(value) -> list[int]:
    """把「1, 2, 5, 10」或 [1, 2, 5, 10] 轉成分鐘串列；不合法就拋 ValueError。"""
    if isinstance(value, str):
        parts = [x for x in value.replace("，", ",").replace("、", ",").split(",") if x.strip()]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise ValueError("等待時間格式不對")
    try:
        mins = [int(str(x).strip()) for x in parts]
    except ValueError:
        raise ValueError("等待時間只能填整數分鐘，用逗號分隔，例如 1, 2, 5, 10")
    if not 1 <= len(mins) <= WAITS_MAX_STEPS:
        raise ValueError(f"等待次數要在 1 到 {WAITS_MAX_STEPS} 次之間")
    if any(not 1 <= m <= WAITS_MAX_MIN for m in mins):
        raise ValueError(f"每次等待要在 1 到 {WAITS_MAX_MIN} 分鐘之間")
    return mins


def waits_seconds(cfg: dict) -> tuple[int, ...]:
    """設定檔裡的等待階梯（秒）。檔案被手動改壞時退回預設，不讓工作失敗。"""
    try:
        return tuple(m * 60 for m in parse_waits(cfg.get("rate_limit_waits")))
    except ValueError:
        return tuple(m * 60 for m in DEFAULT_WAITS_MIN)


def migrate_legacy() -> bool:
    """把舊版 ~/.config/document-translator/config.toml 搬到 app 專屬資料夾。

    用 os.replace 搬（同一個磁碟，原子操作），不是複製：API 金鑰不會同時存在兩處。
    只在 app 啟動時呼叫；測試不會觸發，因此不會動到使用者的真實檔案。
    """
    old = LEGACY_DIR / "config.toml"
    if not old.exists() or CONFIG_PATH.exists():
        return False
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    os.replace(old, CONFIG_PATH)
    os.chmod(CONFIG_PATH, 0o600)
    try:
        LEGACY_DIR.rmdir()            # 只有空資料夾才會被移除
    except OSError:
        pass
    return True


def _model_lists_path() -> Path:
    return CONFIG_DIR / "model-lists.json"


def load_model_lists() -> dict[str, list[str]]:
    """各端點上次抓到的模型清單（不含金鑰）。"""
    import json
    try:
        d = json.loads(_model_lists_path().read_text(encoding="utf-8"))
        return {k: [x for x in v if isinstance(x, str)] for k, v in d.items() if isinstance(v, list)}
    except (OSError, ValueError, AttributeError):
        return {}


def save_model_list(base_url: str, models: list[str]) -> None:
    import json
    d = load_model_lists()
    d[normalize_base_url(base_url)] = list(models)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _model_lists_path().with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_model_lists_path())


def _escape(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def load() -> dict:
    cfg = dict(DEFAULTS)
    cfg["api_keys"] = {}
    cfg["models"] = {}
    cfg["rate_limit_waits"] = list(DEFAULT_WAITS_MIN)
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
    cfg["target_lang"] = normalize_lang(cfg.get("target_lang"))
    cfg["output_mode"] = normalize_output_mode(cfg.get("output_mode"))
    return cfg


def normalize_lang(lang) -> str:
    """不支援的目標語言（例如舊設定裡的簡體中文）一律改回台灣繁體中文。"""
    return lang if lang in LANG_LABELS else "zh-TW"


def normalize_output_mode(mode) -> str:
    """輸出模式：bilingual（雙語對照）或 translated（僅譯文）。"""
    return "translated" if mode == "translated" else "bilingual"


def save(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    lines = ["# 文件翻譯器設定（含 API key，請勿分享）。可直接編輯，存檔後重新開啟設定頁即生效。", ""]
    for k in ("service", "base_url", "model", "target_lang",
              "lang_label", "output_mode", "system_prompt"):
        lines.append(f'{k} = "{_escape(cfg.get(k, ""))}"')
    for k in ("rpm", "batch_size"):
        lines.append(f"{k} = {int(cfg.get(k) or 0)}")
    # save() 原本只寫字串與整數，串列會被默默丟掉，所以要明確處理
    try:
        waits = parse_waits(cfg.get("rate_limit_waits"))
    except ValueError:
        waits = list(DEFAULT_WAITS_MIN)
    lines.append("# 被限流時依序等待的分鐘數（服務有回報等待時間時以服務為準）")
    lines.append("rate_limit_waits = [" + ", ".join(str(m) for m in waits) + "]")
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
