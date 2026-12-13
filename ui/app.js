"use strict";
const TOKEN = window.DT_TOKEN ||
  new URLSearchParams(location.search).get("token") || "";
if (!TOKEN) console.error("沒有取得 token：API 請求會被拒絕");
const $ = (id) => document.getElementById(id);
const CUSTOM = "__custom__";
let pollTimer = null;
let currentJob = null;
let lastJobId = null;

const api = (path, opts = {}) =>
  fetch(path + (path.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(TOKEN),
        { ...opts, headers: { "X-Token": TOKEN, ...(opts.headers || {}) } });

function show(which) {
  for (const id of ["dropzone", "jobCard", "resultCard", "errorCard"]) {
    $(id).hidden = id !== which;
  }
}

/* ---------- 設定 ---------- */
function syncBaseUrlPair() {
  const sel = $("baseUrlPreset"), inp = $("baseUrl");
  const custom = sel.value === CUSTOM;
  inp.hidden = !custom;
  if (!custom) inp.value = sel.value;
}

/* ---------- 模型清單（與擴充功能相同：從端點的 /models 抓，可重新整理） ----------
   每個端點各記一份清單；清單中沒有的模型可選「自訂…」自己輸入。 */
let modelLists = {};

function normBase(u) {
  return (u || "").trim().replace(/\/+$/, "").replace(/\/chat\/completions$/, "").toLowerCase();
}

function renderModelOptions(selected) {
  const sel = $("modelPreset"), inp = $("model");
  const want = selected ?? inp.value.trim();
  const names = [...new Set([...(modelLists[normBase($("baseUrl").value)] || []), want].filter(Boolean))].sort();
  sel.innerHTML = "";
  for (const n of names) sel.add(new Option(n, n));
  sel.add(new Option("自訂…（手動輸入）", CUSTOM));
  sel.value = want && names.includes(want) ? want : CUSTOM;
  inp.value = want;
  syncModelPair();
}

function syncModelPair() {
  const sel = $("modelPreset"), inp = $("model");
  const custom = sel.value === CUSTOM;
  inp.hidden = !custom;
  if (!custom) inp.value = sel.value;
}

async function refreshModels() {
  const msg = $("modelsMsg"), btn = $("refreshModels");
  msg.textContent = "　讀取中…"; msg.style.color = "";
  btn.disabled = true;
  try {
    const r = await api("/api/models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // 用畫面上的即時值，還沒按儲存也能抓；金鑰欄留空＝用這個端點已存的金鑰
      body: JSON.stringify({ base_url: $("baseUrl").value.trim(), api_key: $("apiKey").value.trim() }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || "HTTP " + r.status);
    modelLists[normBase($("baseUrl").value)] = d.models;
    renderModelOptions();
    msg.textContent = d.models.length ? `　找到 ${d.models.length} 個模型` : "　端點沒有列出模型，請選「自訂…」輸入";
    msg.style.color = d.models.length ? "var(--ok)" : "";
  } catch (e) {
    msg.textContent = "　⚠ " + (e.message || e);
    msg.style.color = "var(--err)";
  } finally {
    btn.disabled = false;
  }
}

// 兩種服務各有適用情境，使用者自己決定；這裡只說明取捨與建議速率。
const SERVICE_INFO = {
  "google-free": {
    hint: "免費、不需金鑰。適合快速掌握一份文件在講什麼。" +
          "整本書等大量內容容易被暫時限流——被擋下時會自動等待並續跑，" +
          "已翻好的段落不會重複計費或重譯。",
    rpm: 20,
    rpmHint: "（Google 免費端點建議 20 以下；0＝不限制，但整本書很可能被擋）",
  },
  "openai-compatible": {
    hint: "需要金鑰，依用量計費。整段上下文一起翻，語氣與專有名詞較一致，" +
          "適合要仔細讀完的內容。",
    rpm: 0,
    rpmHint: "（依你的方案而定；0＝不限制）",
  },
};

function applyServiceVisibility() {
  const svc = $("service").value;
  const info = SERVICE_INFO[svc] || SERVICE_INFO["google-free"];
  $("apiFields").hidden = svc !== "openai-compatible";
  const h = $("serviceHint");
  if (h) h.textContent = info.hint;
  const rh = $("rpmHint");
  if (rh) rh.textContent = info.rpmHint;
}

// 切換服務時，若速率還是另一個服務的預設值就跟著換掉；
// 使用者自己調過的數字不要覆蓋。
function suggestRpmForService() {
  const box = $("rpm");
  if (!box) return;
  const cur = String(box.value || "").trim();
  const defaults = Object.values(SERVICE_INFO).map((i) => String(i.rpm));
  if (cur === "" || defaults.includes(cur)) {
    const info = SERVICE_INFO[$("service").value];
    if (info) box.value = String(info.rpm);
  }
}

async function loadConfig() {
  const r = await api("/api/config");
  if (!r.ok) return;
  const c = await r.json();
  $("service").value = c.service || "google-free";
  modelLists = c.model_lists || {};
  $("rpm").value = c.rpm ?? 0;
  $("targetLang").value = c.target_lang || "zh-TW";
  $("outDir").textContent = "輸出位置：" + (c.output_dir || "");
  $("waits").value = (c.rate_limit_waits || [1, 2, 5, 10]).join(", ");
  $("cfgPath").textContent = c.config_path || "";

  const url = c.base_url || "";
  const opts = [...$("baseUrlPreset").options].map((o) => o.value);
  // 存過的網址若不在預設清單，落到「自訂…」並顯示輸入框，不能讓它消失
  $("baseUrlPreset").value = opts.includes(url) && url ? url : CUSTOM;
  $("baseUrl").value = url;
  syncBaseUrlPair();
  renderModelOptions(c.model || "");
  $("modelsMsg").textContent = "";
  applyServiceVisibility();

  $("apiKey").value = "";
  $("apiKey").placeholder = c.has_key
    ? "（此端點已存有金鑰，留空＝不變更）"
    : "留空＝不送 Authorization";
  $("keyHint").textContent = c.has_key ? "已儲存" : "";
}

async function saveConfig() {
  const body = {
    service: $("service").value,
    base_url: $("baseUrl").value.trim(),
    model: $("model").value.trim(),
    rpm: Number($("rpm").value) || 0,
    target_lang: $("targetLang").value,
    rate_limit_waits: $("waits").value,
  };
  // 空白代表「不變更既有金鑰」，不是「清空」
  const key = $("apiKey").value;
  if (key.trim() !== "") body.api_key = key.trim();

  const r = await api("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const msg = $("saveMsg");
  if (r.ok) {
    msg.textContent = "已儲存";
    msg.style.color = "var(--ok)";
  } else {
    const e = await r.json().catch(() => ({}));
    msg.textContent = "儲存失敗：" + (e.error || r.status);
    msg.style.color = "var(--err)";
  }
  return r.ok;
}

/* ---------- 翻譯 ---------- */
async function startTranslate(file) {
  if (!file.name.toLowerCase().endsWith(".epub")) {
    showError("目前只支援 .epub 檔案（PDF 支援製作中）");
    return;
  }
  show("jobCard");
  $("jobName").textContent = file.name;
  $("barFill").style.width = "0%";
  $("jobStage").textContent = "上傳中…";
  $("jobMsg").textContent = "";

  let r;
  try {
    r = await api("/api/translate?name=" + encodeURIComponent(file.name), {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: await file.arrayBuffer(),
    });
  } catch (e) {
    showError("無法送出檔案：" + e.message);
    return;
  }
  if (!r.ok) {
    const e = await r.json().catch(() => ({}));
    showError(e.error || ("伺服器回應 " + r.status));
    return;
  }
  currentJob = (await r.json()).id;
  lastJobId = currentJob;
  poll();
}

function poll() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    if (!currentJob) return;
    let j;
    try {
      const r = await api("/api/job?id=" + currentJob);
      if (!r.ok) throw new Error("找不到工作");
      j = await r.json();
    } catch (e) {
      showError("與背景程式失去連線：" + e.message);
      return;
    }
    $("barFill").style.width = (j.percent || 0) + "%";
    $("jobStage").textContent = j.stage || "";
    $("jobMsg").textContent = j.message || "";

    if (j.state === "done") {
      show("resultCard");
      $("resultText").textContent =
        `完成：${j.message}，共 ${j.requests} 次請求。\n輸出：${j.output}`;
      currentJob = null;
      return;
    }
    if (j.state === "error") {
      showError(j.error || "翻譯失敗");
      currentJob = null;
      return;
    }
    poll();
  }, 600);
}

function showError(text) {
  clearTimeout(pollTimer);
  currentJob = null;
  show("errorCard");
  $("errorText").textContent = text;
}

/* ---------- 事件 ---------- */
$("dropzone").addEventListener("click", () => $("fileInput").click());
$("dropzone").addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("fileInput").click(); }
});
$("fileInput").addEventListener("change", (e) => {
  if (e.target.files[0]) startTranslate(e.target.files[0]);
  e.target.value = "";
});
for (const ev of ["dragenter", "dragover"]) {
  $("dropzone").addEventListener(ev, (e) => {
    e.preventDefault(); $("dropzone").classList.add("over");
  });
}
for (const ev of ["dragleave", "drop"]) {
  $("dropzone").addEventListener(ev, () => $("dropzone").classList.remove("over"));
}
$("dropzone").addEventListener("drop", (e) => {
  e.preventDefault();
  const f = e.dataTransfer.files[0];
  if (f) startTranslate(f);
});

$("settingsBtn").addEventListener("click", async () => {
  $("saveMsg").textContent = "";
  await loadConfig();
  $("settings").showModal();
});
$("errSettings").addEventListener("click", async () => {
  await loadConfig(); $("settings").showModal();
});
$("service").addEventListener("change", () => {
  applyServiceVisibility();
  suggestRpmForService();
});
$("baseUrlPreset").addEventListener("change", () => {
  syncBaseUrlPair(); loadKeyHint(); $("modelsMsg").textContent = "";
  // 換端點：原本選的模型若不在新端點的清單裡就清掉，避免拿別家的模型名稱去呼叫
  const cur = $("model").value.trim();
  renderModelOptions((modelLists[normBase($("baseUrl").value)] || []).includes(cur) ? cur : "");
});
$("baseUrl").addEventListener("change", () => { loadKeyHint(); renderModelOptions(); });
$("modelPreset").addEventListener("change", () => {
  syncModelPair();
  if ($("modelPreset").value === CUSTOM) $("model").focus();
});
$("refreshModels").addEventListener("click", refreshModels);

async function loadKeyHint() {
  // 切換端點時提示該端點是否已存金鑰
  const r = await api("/api/config");
  if (!r.ok) return;
  const c = await r.json();
  const cur = ($("baseUrl").value || "").trim().toLowerCase().replace(/\/+$/, "");
  const known = (c.known_endpoints || []).includes(cur);
  $("keyHint").textContent = known ? "此端點已存有金鑰" : "";
  $("apiKey").placeholder = known
    ? "（留空＝沿用已存金鑰）" : "留空＝不送 Authorization";
}

$("settings").addEventListener("close", async () => {
  if ($("settings").returnValue === "save") await saveConfig();
});
$("saveBtn").addEventListener("click", () => { $("settings").returnValue = "save"; });

$("cancelBtn").addEventListener("click", async () => {
  if (currentJob) await api("/api/cancel?id=" + currentJob, { method: "POST" });
  $("jobStage").textContent = "取消中…";
});
$("revealBtn").addEventListener("click", async () => {
  // 結果卡片顯示時 currentJob 已清空，改用最後一次的輸出路徑
  if (lastJobId) await api("/api/reveal?id=" + lastJobId);
});
$("againBtn").addEventListener("click", () => show("dropzone"));
$("errAgain").addEventListener("click", () => show("dropzone"));

$("revealCfg").addEventListener("click", () => api("/api/reveal_config", { method: "POST" }));
