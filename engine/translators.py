"""翻譯後端：Google 免費端點與任意 OpenAI 相容 API。

沿用 Local_Translator 擴充功能驗證過的作法：
- Google 走 translate_a/single?client=gtx（實測可用；pdf2zh-next 內建的
  translate.google.com/m 已被 Google 擋下，回 429）
- LLM 走 /chat/completions，批次以 JSON {"t":[...]} 回傳，數量不符就退回逐句
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

import requests

log = logging.getLogger(__name__)

GOOGLE_ENDPOINT = "https://translate.googleapis.com/translate_a/single"
# Google 單次請求的安全長度上限（實際限制約 5000，留餘裕）
GOOGLE_MAX_CHARS = 4500


class TranslationError(RuntimeError):
    """翻譯失敗。"""


class FatalTranslationError(TranslationError):
    """設定或認證問題：重試也沒用，應該立刻中止整個工作。"""


class TransientError(TranslationError):
    """伺服器端暫時性錯誤（5xx）：通常是過載的前兆，退避後可重試。"""


class RateLimitError(TranslationError):
    """暫時性的速率限制：可以退避後重試。"""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        # 服務自己說要等幾秒（HTTP Retry-After）；沒說就是 None
        self.retry_after = retry_after


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Retry-After 可以是秒數或 HTTP 日期。看不懂就回 None（改用設定的等待階梯）。"""
    if not value:
        return None
    v = value.strip()
    if v.isdigit():
        return float(v)
    try:
        from email.utils import parsedate_to_datetime
        import time as _t
        when = parsedate_to_datetime(v).timestamp()
        return max(0.0, when - (_t.time() if now is None else now))
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


@dataclass
class Usage:
    """累計用量，讓介面能顯示「這份文件花了多少」。"""
    requests: int = 0
    chars: int = 0


class BaseBackend:
    name = "base"

    def __init__(self, target_lang: str = "zh-TW", rpm: int = 0):
        self.target_lang = target_lang
        self.usage = Usage()
        # rpm=0 代表不限制；否則換算成每次請求的最小間隔
        self._interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self._next_slot = 0.0

    @property
    def rpm(self) -> int:
        """目前速率（每分鐘請求數）；0 代表不限制。"""
        return int(60.0 / self._interval) if self._interval else 0

    @rpm.setter
    def rpm(self, value: int) -> None:
        self._interval = 60.0 / value if value and value > 0 else 0.0
        self._next_slot = 0.0

    def _pace(self):
        if self._interval <= 0:
            return
        now = time.monotonic()
        wait = self._next_slot - now
        if wait > 0:
            time.sleep(wait)
            now = time.monotonic()
        self._next_slot = max(now, self._next_slot) + self._interval

    def translate_batch(self, texts: list[str]) -> list[str]:
        raise NotImplementedError


class GoogleFreeBackend(BaseBackend):
    """Google 翻譯網頁版的非官方免費端點。不需 API key、不花錢。

    沒有批次 API，因此逐段送出；用 rpm 控制速率避免被擋。
    """
    # 每段各送一次請求：快取要逐段存，否則批次中途被限流會丟掉已翻好的段落
    one_request_per_segment = True

    name = "google-free"

    def __init__(self, target_lang: str = "zh-TW", rpm: int = 0, session=None):
        # 免費端點容易因為爆量被擋，預設給一個保守的速率
        super().__init__(target_lang, rpm if rpm else 60)
        self.session = session or requests.Session()

    def _one(self, text: str) -> str:
        self._pace()
        r = self.session.get(
            GOOGLE_ENDPOINT,
            params={
                "client": "gtx", "sl": "auto", "tl": self.target_lang,
                "dt": "t", "q": text,
            },
            timeout=30,
        )
        if r.status_code == 429:
            raise RateLimitError(
                "Google 免費端點暫時擋下請求（429）。請降低速率或改用 API。",
                retry_after=parse_retry_after(r.headers.get("Retry-After")),
            )
        if r.status_code >= 500:
            # 免費端點過載時先回 5xx，這通常是被擋下的前兆
            raise TransientError(f"Google 端點暫時無法回應（{r.status_code}）")
        r.raise_for_status()
        data = r.json()
        self.usage.requests += 1
        self.usage.chars += len(text)
        return "".join(seg[0] for seg in data[0] if seg and seg[0])

    def translate_batch(self, texts: list[str]) -> list[str]:
        out = []
        for t in texts:
            if not t.strip():
                out.append(t)
                continue
            # 過長的段落要切開，否則端點會截斷
            if len(t) <= GOOGLE_MAX_CHARS:
                out.append(self._one(t))
            else:
                parts, buf = [], ""
                for sent in re.split(r"(?<=[。．.!?！？\n])", t):
                    if len(buf) + len(sent) > GOOGLE_MAX_CHARS and buf:
                        parts.append(self._one(buf))
                        buf = sent
                    else:
                        buf += sent
                if buf:
                    parts.append(self._one(buf))
                out.append("".join(parts))
        return out


class OpenAICompatBackend(BaseBackend):
    """任何 OpenAI 相容端點（Gemini / Grok / OpenAI / DeepSeek …）。"""

    name = "openai-compatible"

    DEFAULT_PROMPT = (
        "你是專業翻譯。將使用者提供的每個片段翻譯成{lang}。"
        "保持原意與語氣，不要增刪內容，不要加註解。"
        "專有名詞、程式碼、數學式維持原樣。"
        "文中若有 <b1>…</b1>、{{v1}} 這類標記，原樣保留在對應位置，不要翻譯或刪除。"
    )

    def __init__(self, base_url: str, model: str, api_key: str = "",
                 target_lang: str = "zh-TW", rpm: int = 0,
                 lang_label: str = "台灣繁體中文", session=None,
                 system_prompt: str = "", temperature: float = 0.3):
        super().__init__(target_lang, rpm)
        self.base_url = (base_url or "").strip().rstrip("/")
        self.base_url = re.sub(r"/chat/completions$", "", self.base_url)
        if not self.base_url:
            raise FatalTranslationError("尚未設定 API Base URL（請到設定頁填寫）")
        self.model = model
        self.api_key = api_key
        self.lang_label = lang_label
        self.temperature = temperature
        self.system_prompt = system_prompt or self.DEFAULT_PROMPT.format(lang=lang_label)
        self.session = session or requests.Session()

    def _headers(self):
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def _chat(self, system: str, user: str, json_mode: bool) -> str:
        self._pace()
        body = {
            "model": self.model,
            "stream": False,
            "temperature": self.temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        r = self.session.post(
            f"{self.base_url}/chat/completions",
            headers=self._headers(), json=body, timeout=180,
        )
        # 部分端點不吃 response_format，被拒時不帶該欄位重試一次
        if json_mode and r.status_code in (400, 422):
            body.pop("response_format", None)
            r = self.session.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(), json=body, timeout=180,
            )
        if r.status_code in (401, 403):
            raise FatalTranslationError(
                f"API 金鑰無效或沒有權限（{r.status_code}）。請到設定頁檢查金鑰。")
        if r.status_code == 404:
            raise FatalTranslationError(
                "找不到端點或模型（404）。請檢查 Base URL 與模型名稱。")
        if r.status_code == 429:
            raise RateLimitError("API 配額或速率上限（429）。請調低 RPM 或稍後再試。",
                                 retry_after=parse_retry_after(r.headers.get("Retry-After")))
        if r.status_code >= 500:
            raise TransientError(f"API 伺服器暫時無法回應（{r.status_code}）")
        r.raise_for_status()
        self.usage.requests += 1
        self.usage.chars += len(user)
        return r.json()["choices"][0]["message"]["content"]

    @staticmethod
    def _strip_think(s: str) -> str:
        """清掉思考型模型的 <think> 區塊。"""
        return re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()

    @staticmethod
    def _extract_json(s: str):
        s = OpenAICompatBackend._strip_think(s)
        s = re.sub(r"^```(?:json)?|```$", "", s.strip(), flags=re.M).strip()
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", s, re.S)
            if not m:
                return None
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                return None

    def translate_batch(self, texts: list[str]) -> list[str]:
        idx = [i for i, t in enumerate(texts) if t.strip()]
        if not idx:
            return list(texts)
        payload = [texts[i] for i in idx]

        system = (
            f"{self.system_prompt}\n"
            '只輸出 JSON：{"t":["譯文1","譯文2",...]}，'
            "陣列長度必須與輸入片段數完全相同，順序一致。"
        )
        user = json.dumps({"segments": payload}, ensure_ascii=False)
        parsed = self._extract_json(self._chat(system, user, json_mode=True))

        out = list(texts)
        got = parsed.get("t") if isinstance(parsed, dict) else None
        if isinstance(got, list) and len(got) == len(payload):
            for i, v in zip(idx, got):
                out[i] = str(v)
            return out

        # 數量對不上就逐句翻，寧可慢也不要錯位
        log.warning("批次回傳數量不符，退回逐句翻譯（%d 段）", len(payload))
        single_sys = f"{self.system_prompt}\n只輸出譯文本身，不要任何額外說明。"
        for i in idx:
            out[i] = self._strip_think(self._chat(single_sys, texts[i], json_mode=False))
        return out


def make_backend(cfg: dict) -> BaseBackend:
    """依設定建立後端。cfg 來自設定頁／TOML。"""
    service = (cfg.get("service") or "google-free").strip()
    target = cfg.get("target_lang") or "zh-TW"
    rpm = int(cfg.get("rpm") or 0)
    if service == "google-free":
        return GoogleFreeBackend(target_lang=target, rpm=rpm)
    if service in ("openai-compatible", "custom"):
        return OpenAICompatBackend(
            base_url=cfg.get("base_url", ""),
            model=cfg.get("model", ""),
            api_key=cfg.get("api_key", ""),
            target_lang=target, rpm=rpm,
            lang_label=cfg.get("lang_label", "台灣繁體中文"),
            system_prompt=cfg.get("system_prompt", ""),
        )
    raise FatalTranslationError(f"未知的翻譯服務：{service}")


def list_models(base_url: str, api_key: str = "", session=None, timeout: float = 15) -> list[str]:
    """OpenAI 相容端點的 GET /models。回傳排序後的模型 id；失敗拋 TranslationError（訊息給人看）。"""
    base = re.sub(r"/chat/completions$", "", (base_url or "").strip().rstrip("/"))
    if not base:
        raise TranslationError("請先填 API Base URL")
    h = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    sess = session or requests
    try:
        r = sess.get(f"{base}/models", headers=h, timeout=timeout)
    except requests.RequestException:
        raise TranslationError(f"無法連線 {base}：請確認 Base URL 正確、網路可用")
    if r.status_code in (401, 403):
        raise TranslationError("金鑰無效或沒有權限（HTTP %d）。請確認這個端點的 API Key" % r.status_code)
    if r.status_code == 404:
        raise TranslationError("這個端點沒有提供模型清單，請在「自訂…」手動輸入模型名稱")
    if r.status_code >= 400:
        raise TranslationError(f"HTTP {r.status_code}：{r.text[:150]}")
    try:
        data = r.json()
    except ValueError:
        raise TranslationError("回應不是 JSON，這個網址可能不是 OpenAI 相容的 API")
    items = data if isinstance(data, list) else (data.get("data") or data.get("models") or [])
    ids = set()
    for m in items:
        mid = m.get("id") or m.get("name") if isinstance(m, dict) else m
        if not isinstance(mid, str) or not mid:
            continue
        # Gemini 回傳 "models/gemini-…"，聊天端點用不帶前綴的名稱
        mid = mid.removeprefix("models/")
        # 嵌入模型不能拿來翻譯
        if "embed" in mid.lower():
            continue
        ids.add(mid)
    return sorted(ids)
