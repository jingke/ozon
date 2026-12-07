/* Ozon Pipeline Studio — dependency-free single-page UI. */
(() => {
  "use strict";

  const ICONS = {
    spark: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Z"/><path d="M19 16l.7 2.1L22 19l-2.3.9L19 22l-.7-2.1L16 19l2.3-.9L19 16Z"/>',
    upload: '<path d="M12 16V4"/><path d="m7 9 5-5 5 5"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
    play: '<path d="m8 5 11 7-11 7V5Z"/>',
    layers: '<path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5"/><path d="m3 16 9 5 9-5"/>',
    grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    image: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/>',
    file: '<path d="M6 2h8l4 4v16H6z"/><path d="M14 2v4h4"/>',
    check: '<path d="m4 12 5 5L20 6"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    arrow: '<path d="M5 12h14"/><path d="m13 6 6 6-6 6"/>',
    x: '<path d="M6 6l12 12M18 6 6 18"/>',
    refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>',
    shield: '<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3Z"/><path d="m9 12 2 2 4-4"/>',
    model: '<rect x="3" y="4" width="18" height="14" rx="2"/><path d="M7 8h10M7 12h6"/>',
    chevron: '<path d="m9 18 6-6-6-6"/>',
    database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
    cpu: '<rect x="7" y="7" width="10" height="10" rx="1"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M1 9h3M1 15h3M20 9h3M20 15h3"/>',
    split: '<path d="M12 3v6"/><path d="M6 21v-4a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v4"/><path d="M6 9V7a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v2"/>',
    download: '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M4 21h16"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
    alert: '<path d="M12 3 2 21h20L12 3Z"/><path d="M12 9v5M12 18h.01"/>',
    external: '<path d="M14 3h7v7"/><path d="M10 14 21 3"/><path d="M21 14v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h6"/>',
    folder: '<path d="M3 6a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6Z"/>',
    clock2: '<path d="M12 8v4l2 1.5"/><circle cx="12" cy="12" r="9"/>',
  };

  const CARD_LABELS = { hero: "首图", detail: "细节", benefit: "卖点", function: "功能", dimensions: "尺寸", scene: "场景" };
  const PROVIDER_LABELS = { nervgate: "NervGate", modelscope: "ModelScope", pollinations: "Pollinations", cloudflare: "Cloudflare", comfyui: "本地 ComfyUI" };
  function providerLabel(id) { return PROVIDER_LABELS[id] || id || "云端"; }
  function renderLabel(renderer, provider) { return renderer === "local" ? "本地排版" : provider ? `${providerLabel(provider)} 生图` : "模型生图"; }
  const STEP_ICONS = {
    load_product: "database", plan_cards: "spark", select_photos: "layers",
    render_card: "image", quality_check: "shield", visual_review: "grid",
    retry_review: "refresh", finish: "check",
  };
  const PHASES = {
    reference: { label: "选参考", color: "phase-reference" },
    generate: { label: "生成", color: "phase-generate" },
    composite: { label: "合成", color: "phase-composite" },
    typeset: { label: "排版", color: "phase-typeset" },
    review: { label: "复核", color: "phase-review" },
    visual: { label: "视觉", color: "phase-visual" },
  };
  const STATUS = {
    done: { label: "完成", pill: "ok" },
    complete: { label: "完成", pill: "ok" },
    running: { label: "运行中", pill: "run" },
    pending: { label: "等待", pill: "neutral" },
    failed: { label: "失败", pill: "bad" },
    skipped: { label: "未启用", pill: "skip" },
    unknown: { label: "未知", pill: "neutral" },
  };
  const REVIEW_STATUS = { pass: "通过", review: "需复核", pending: "待复核", unavailable: "不可用" };

  const state = {
    catalog: null,
    runs: [],
    view: null,
    setup: null,
    poll: null,
    drawer: null,
    routeToken: 0,
  };

  // ---------- utilities ----------
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  const icon = (name, cls = "") => `<svg class="icon ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ICONS.info}</svg>`;
  const fmtDur = (ms) => {
    if (ms == null || Number.isNaN(Number(ms))) return "—";
    const value = Number(ms);
    if (value < 1000) return `${Math.round(value)} ms`;
    if (value < 60000) return `${(value / 1000).toFixed(value < 10000 ? 1 : 0)} s`;
    const minutes = Math.floor(value / 60000);
    const seconds = Math.round((value % 60000) / 1000);
    return `${minutes}m ${String(seconds).padStart(2, "0")}s`;
  };
  const fmtBytes = (bytes) => {
    if (!bytes) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    const index = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
    return `${(bytes / Math.pow(1024, index)).toFixed(index ? 1 : 0)} ${units[index]}`;
  };
  const fmtDate = (value) => {
    if (!value) return "—";
    try {
      return new Date(value).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
    } catch { return value; }
  };
  const runStatus = (status) => STATUS[status] || STATUS.unknown;
  const pill = (status) => {
    const item = runStatus(status);
    return `<span class="pill ${item.pill}">${item.label}</span>`;
  };
  const dotClass = (status) => status === "done" ? "ok" : status === "running" ? "run" : status === "failed" ? "bad" : "";
  const runIsActive = (status) => status === "running" || status === "unknown";
  const fileUrl = (path) => `/api/runs/${encodeURIComponent(state.view?.run_id || "")}/file?path=${encodeURIComponent(path)}`;
  const safeJson = (value) => esc(JSON.stringify(value, null, 2));
  const isImage = (file) => file?.kind === "image";
  const isJson = (file) => file?.kind === "json";

  async function api(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    });
    const text = await response.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { data = { error: text }; }
    if (!response.ok) throw new Error(data.error || `${response.status} ${response.statusText}`);
    return data;
  }

  function toast(message, kind = "") {
    const root = $("#toast-root");
    const node = document.createElement("div");
    node.className = `toast ${kind}`;
    node.innerHTML = `${icon(kind === "error" ? "alert" : kind === "success" ? "check" : "info")}<span>${esc(message)}</span>`;
    root.appendChild(node);
    setTimeout(() => {
      node.style.opacity = "0";
      node.style.transition = "opacity .2s";
      setTimeout(() => node.remove(), 220);
    }, 4200);
  }

  function setLoading() {
    $("#view").innerHTML = `<div class="loading"><span class="spinner"></span><span>正在读取归档…</span></div>`;
  }

  function renderError(title, message) {
    $("#view").innerHTML = `
      <div class="error-page">
        ${icon("alert", "icon-lg")}
        <h2>${esc(title)}</h2>
        <p>${esc(message)}</p>
        <div style="margin-top:18px"><button class="btn" data-action="home">${icon("arrow")} 返回首页</button></div>
      </div>`;
  }

  // ---------- rail ----------
  function renderRail() {
    const catalog = state.catalog || {};
    const runs = (state.runs || []).filter((item) => !item.read_only);
    const samples = (catalog.samples || []);
    $("#run-count").textContent = String(runs.length);
    const active = state.view?.run_id;
    $("#run-list").innerHTML = runs.length ? runs.slice(0, 14).map((run) => `
      <button class="rail-item ${run.run_id === active ? "active" : ""}" data-action="open-run" data-id="${esc(run.run_id)}" title="${esc(run.title || run.run_id)}">
        <span class="dot ${dotClass(run.status === "complete" ? "done" : run.status)}"></span>
        <span class="rail-name">${esc(run.title || run.run_id)}<span class="rail-sub">${esc(fmtDate(run.updated_at))} · ${run.cards || 0} 张</span></span>
      </button>`).join("") : `<div class="rail-item" style="color:#66758c;cursor:default"><span class="dot"></span><span class="rail-name">还没有运行记录</span></div>`;
    $("#sample-list").innerHTML = samples.slice(0, 6).map((sample) => `
      <button class="rail-item ${sample.run_id === active ? "active" : ""}" data-action="open-run" data-id="${esc(sample.run_id)}" title="${esc(sample.title)}">
        <span class="dot ok"></span>
        <span class="rail-name">${esc(sample.name)}<span class="rail-sub">${sample.cards || 0} 张 · 只读</span></span>
      </button>`).join("");
    const env = [];
    env.push(`<div class="env-row"><span class="env-dot ${catalog.reasoning_ready ? "ok" : "off"}"></span><span>推理接口 ${catalog.reasoning_ready ? "已配置" : "未配置"}</span></div>`);
    env.push(`<div class="env-row"><span class="env-dot ${catalog.image_ready ? "ok" : "off"}"></span><span>生图接口 ${catalog.image_ready ? "已配置" : "未配置"}</span></div>`);
    env.push(`<div class="env-row"><span class="env-dot ok"></span><span>本地服务 · ${esc(catalog.image_provider || "nervgate")}</span></div>`);
    $("#env-foot").innerHTML = env.join("");
  }

  async function ensureCatalog() {
    if (!state.catalog) state.catalog = await api("/api/config");
    return state.catalog;
  }

  async function loadRuns() {
    const data = await api("/api/runs");
    state.runs = data.runs || [];
    return state.runs;
  }

  // ---------- home ----------
  function homeRunRow(run) {
    const status = run.status === "complete" ? "done" : run.status;
    return `<button class="run-row" data-action="open-run" data-id="${esc(run.run_id)}">
      <span class="rr-icon">${icon(run.read_only ? "layers" : "grid")}</span>
      <span style="min-width:0">
        <span class="rr-title">${esc(run.title || run.run_id)}</span>
        <span class="rr-sub">${esc(run.run_id)} · ${esc(fmtDate(run.updated_at))}</span>
      </span>
      <span class="rr-cards">${run.cards || 0} 张</span>
      <span class="rr-arrow">${icon("chevron")}</span>
    </button>`;
  }

  function sampleCard(sample) {
    const canRun = sample.evidence_available && sample.input_available;
    return `<div class="sample-card card">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
        <span class="chip mono">${esc(sample.name)}</span>
        <span class="chip">${sample.cards || 0} 张</span>
      </div>
      <h3 style="margin-top:9px">${esc(sample.title || sample.name)}</h3>
      <div class="sample-meta">${esc(sample.run_id)}</div>
      <div class="sample-actions">
        <button class="btn btn-sm" data-action="open-run" data-id="${esc(sample.run_id)}">查看归档</button>
        <button class="btn btn-sm ${canRun ? "btn-primary" : ""}" data-action="run-sample" data-id="${esc(sample.run_id)}" ${canRun ? "" : "disabled title=\"该示例缺少输入或 evidence，无法离线运行\""}>${icon("play", "icon-sm")} ${canRun ? "离线重跑" : "仅查看归档"}</button>
      </div>
    </div>`;
  }

  function renderHome() {
    const runs = (state.runs || []).filter((item) => !item.read_only);
    const samples = state.catalog?.samples || [];
    const complete = (state.runs || []).filter((item) => item.status === "complete").length;
    const cards = (state.runs || []).reduce((sum, item) => sum + (item.cards || 0), 0);
    const recent = runs.slice(0, 6);
    $("#view").innerHTML = `
      <section class="hero">
        <div>
          <div class="eyebrow">Ozon image agent · observatory</div>
          <h1>看清每一张图<br>是<em>怎么被生产</em>出来的</h1>
          <p class="lede">上传 1688 采集数据，选择推理与生图模型，然后沿着流水线观察规划、并行出图、排版、校验与复核的每一步。所有耗时和产物都来自真实的归档事件。</p>
          <div class="hero-actions">
            <button class="btn btn-primary" data-action="new">${icon("spark")} 新建任务</button>
            <button class="btn btn-ghost" data-action="open-run" data-id="sample-wpt-red">${icon("play")} 打开示例</button>
          </div>
        </div>
        <div class="hero-visual">
          <div class="mini-pipe">
            <div class="mini-stage"><span class="ms-icon">${icon("database", "icon-sm")}</span><span><strong>载入 1688 数据</strong><small>选择 offer 与 SKU</small></span><span class="ms-time">0.4s</span></div>
            <div class="mini-stage"><span class="ms-icon">${icon("spark", "icon-sm")}</span><span><strong>规划六张卡片</strong><small>事实 · 文案 · 素材绑定</small></span><span class="ms-time">12.8s</span></div>
            <div class="mini-fan"><span></span><span></span><span></span><span></span></div>
            <div class="mini-stage"><span class="ms-icon">${icon("shield", "icon-sm")}</span><span><strong>校验与视觉复核</strong><small>逐卡并行，问题可回退</small></span><span class="ms-time">4.1s</span></div>
            <div class="mini-stage"><span class="ms-icon">${icon("check", "icon-sm")}</span><span><strong>归档完成</strong><small>manifest 与全部产物</small></span><span class="ms-time">0.1s</span></div>
          </div>
        </div>
      </section>

      <div class="home-stats">
        <div class="stat card"><span class="stat-icon">${icon("folder")}</span><div class="stat-label">本地运行</div><div class="stat-value">${runs.length}</div><div class="stat-sub">全部归档 ${complete} 个已完成</div></div>
        <div class="stat card"><span class="stat-icon">${icon("image")}</span><div class="stat-label">已生成卡片</div><div class="stat-value">${cards}</div><div class="stat-sub">含只读示例归档</div></div>
        <div class="stat card"><span class="stat-icon">${icon("layers")}</span><div class="stat-label">流水线节点</div><div class="stat-value">8</div><div class="stat-sub">6 张卡并行生产</div></div>
        <div class="stat card"><span class="stat-icon">${icon("database")}</span><div class="stat-label">只读示例</div><div class="stat-value">${samples.length}</div><div class="stat-sub">无需 API 即可查看</div></div>
      </div>

      <section class="section">
        <div class="section-head"><div><h2>最近运行</h2><p>点击任意归档，查看完整流水线与每张卡的耗时。</p></div><div class="section-actions"><button class="btn btn-sm" data-action="refresh-home">${icon("refresh", "icon-sm")} 刷新</button></div></div>
        <div class="home-grid">
          <div class="run-list">${recent.length ? recent.map(homeRunRow).join("") : `<div class="empty card">${icon("folder")}<strong>还没有运行记录</strong><p>新建任务，或打开一个只读示例。</p></div>`}</div>
          <div>${samples.slice(0, 2).map(sampleCard).join("")}</div>
        </div>
      </section>

      <section class="section">
        <div class="section-head"><div><h2>流水线一览</h2><p>一个主链 + 六条并行卡片产线。每一步的产出都能在归档详情里打开。</p></div></div>
        <div class="pipeline-map">
          <div class="map-stage"><div class="ms-num">01 · INPUT</div><div class="ms-title">载入与选择</div><div class="ms-desc">解析 collector，选择 offer / SKU，下载并校验素材。</div><div class="ms-tags"><span class="chip">1688 JSON</span><span class="chip">evidence</span></div></div>
          <div class="map-stage"><div class="ms-num">02 · PLAN</div><div class="ms-title">事实与规划</div><div class="ms-desc">提取事实、生成六张卡的俄语文案，并绑定可核实素材。</div><div class="ms-tags"><span class="chip">facts</span><span class="chip">plan</span><span class="chip">copy</span></div></div>
          <div class="map-stage"><div class="ms-num">03 · PARALLEL</div><div class="ms-title">六卡并行</div><div class="ms-desc">每张卡独立走参考选择、生图/合成、Pillow 排版。</div><div class="ms-tags"><span class="chip blue">6 lanes</span><span class="chip">900×1200</span></div></div>
          <div class="map-stage"><div class="ms-num">04 · VERIFY</div><div class="ms-title">校验与复核</div><div class="ms-desc">确定性 QA + 可选视觉复核，失败可回退重试。</div><div class="ms-tags"><span class="chip green">qa</span><span class="chip teal">vision</span></div></div>
          <div class="map-fan"><span></span><span></span><span></span><span></span><span></span><span></span></div>
        </div>
      </section>`;
    renderRail();
  }

  // ---------- setup ----------
  function newSetup() {
    const catalog = state.catalog || {};
    const models = catalog.models || [];
    return {
      collector: null, evidence: null, fileName: null, evidenceName: null,
      inspect: null, offer: null, sku: null, inspecting: false,
      analysis: "model",
      model: catalog.configured_model || models[0]?.id || "",
      renderer: catalog.image_model ? "nervgate" : "local",
      imageProvider: catalog.image_provider || "nervgate",
      imageModel: catalog.image_model || "",
      visualReview: false,
      retries: 3,
      photoFor: [],
      error: null,
      starting: false,
    };
  }

  function currentOffer(setup) {
    const offers = setup.inspect?.offers || [];
    return offers.find((item) => String(item.offer_id) === String(setup.offer)) || offers[0] || null;
  }

  function setupValidity(setup) {
    if (!setup.collector) return "先上传一份 1688 collector JSON。";
    if (!setup.inspect) return "正在解析或者解析失败，请检查 JSON。";
    if (!setup.sku) return "选择一个 SKU。";
    if (setup.analysis === "model" && !setup.model && !state.catalog?.configured_model) return "模型分析模式需要选择一个 LLM 模型。";
    if (setup.analysis === "evidence" && !setup.evidence) return "证据模式需要同时上传 evidence.json。";
    if (setup.renderer === "nervgate" && !setup.imageModel && !state.catalog?.image_model) return "云端渲染需要填写生图模型。";
    return null;
  }

  function dropzone(slot) {
    const setup = state.setup;
    const isCollector = slot === "collector";
    const name = isCollector ? setup.fileName : setup.evidenceName;
    return `<div class="dropzone" data-drop="${slot}" role="button" tabindex="0">
      <span class="dz-icon">${icon(isCollector ? "upload" : "shield")}</span>
      <span class="dz-title">${isCollector ? "1688 collector JSON" : "evidence.json（可选）"}</span>
      <span class="dz-hint">${isCollector ? "点击或拖入文件 · 支持单个对象或数组" : "已核实的事实与本地素材说明"}</span>
      ${name ? `<span class="dz-file">${icon("check", "icon-sm")}<span class="file-name">${esc(name)}</span><button class="clear" data-action="clear-upload" data-slot="${slot}" title="移除">${icon("x", "icon-sm")}</button></span>` : ""}
      <input type="file" accept=".json,application/json" name="${slot}-file" id="${slot}-file" hidden>
    </div>`;
  }

  function renderSetup() {
    const setup = state.setup || (state.setup = newSetup());
    const catalog = state.catalog || {};
    const offers = setup.inspect?.offers || [];
    const offer = currentOffer(setup);
    const skus = offer?.skus || [];
    const validity = setupValidity(setup);
    const modelOptions = (catalog.models || []).map((item) => `<option value="${esc(item.id)}">${esc(item.label)}</option>`).join("");
    const imageModelOptions = (catalog.image_models || []).map((item) => `<option value="${esc(item)}"></option>`).join("");
    const statusChip = setup.inspect ? `<span class="chip green">${icon("check", "icon-sm")} 已解析</span>` : `<span class="chip">等待上传</span>`;
    $("#view").innerHTML = `
      <div class="page-head">
        <div>
          <button class="btn btn-ghost btn-sm back" data-action="home">${icon("arrow", "icon-sm")} 返回归档</button>
          <h1>新建一个可观察的任务</h1>
          <p>输入采集数据，确认模型和渲染方式。开始后，页面会实时显示每一步与每张卡的耗时、状态和产物。</p>
        </div>
        <div class="run-actions">${statusChip}</div>
      </div>
      <div class="setup">
        <div class="setup-main">
          <section class="panel card">
            <div class="panel-head"><div class="title-wrap"><span class="step-num">1</span><div><h2>输入数据</h2><p>collector 必填；evidence 让事实与图片选择离线可核实。</p></div></div></div>
            <div class="drop-grid">${dropzone("collector")}${dropzone("evidence")}</div>
            ${setup.inspect ? `
              <div class="input-grid">
                <div class="field">
                  <label>商品</label>
                  <div style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(offer?.title || "")}">${esc(offer?.title || "未命名商品")}</div>
                  <div class="help">offer ${esc(offer?.offer_id)} · ${offer?.images || 0} 张主图 · ${offer?.detail_images || 0} 张详情图</div>
                </div>
                <div class="field">
                  <label>选择 offer</label>
                  <select class="select" name="offer">${offers.map((item) => `<option value="${esc(item.offer_id)}" ${String(item.offer_id) === String(setup.offer) ? "selected" : ""}>${esc(item.offer_id)} · ${esc(item.title || "未命名")}</option>`).join("")}</select>
                </div>
                <div class="field" style="grid-column:1/-1">
                  <label>选择 SKU</label>
                  ${skus.length ? `<select class="select" name="sku">${skus.map((item) => `<option value="${esc(item.id)}" ${String(item.id) === String(setup.sku) ? "selected" : ""}>${esc(item.id)} · ${esc(item.name || "默认规格")}</option>`).join("")}</select>` : `<div class="error-box">这个 offer 没有 skuList，无法运行。请换一个 offer 或补充数据。</div>`}
                </div>
              </div>
              ${setup.inspect.evidence ? `<div class="notice info" style="margin-top:12px">${icon("shield", "icon-sm")}<div><strong>evidence 已就绪</strong> · ${setup.inspect.evidence.assets?.length || 0} 个本地素材，${setup.inspect.evidence.observations || 0} 条观察。证据模式下不会调用推理模型提取事实。</div></div>` : ""}
            ` : ""}
            ${setup.error ? `<div class="error-box">${icon("alert", "icon-sm")} ${esc(setup.error)}</div>` : ""}
          </section>

          <section class="panel card">
            <div class="panel-head"><div class="title-wrap"><span class="step-num">2</span><div><h2>分析与渲染</h2><p>决定事实从哪里来，以及成图是否调用生图模型。</p></div></div></div>
            <div class="segmented">
              <label class="segment ${setup.analysis === "evidence" ? "active" : ""}"><input type="radio" name="analysis" value="evidence" ${setup.analysis === "evidence" ? "checked" : ""}><span class="seg-title">${icon("shield", "icon-sm")} 证据模式</span><span class="seg-desc">使用已核实的 evidence 事实，离线、可重复，适合示例与回归。</span></label>
              <label class="segment ${setup.analysis === "model" ? "active" : ""}"><input type="radio" name="analysis" value="model" ${setup.analysis === "model" ? "checked" : ""}><span class="seg-title">${icon("spark", "icon-sm")} 模型分析</span><span class="seg-desc">让推理模型从商品图中提取事实、选择素材并规划卡片。</span></label>
            </div>
            <div class="divider"></div>
            <div class="segmented">
              <label class="segment ${setup.renderer === "local" ? "active" : ""}"><input type="radio" name="renderer" value="local" ${setup.renderer === "local" ? "checked" : ""}><span class="seg-title">${icon("image", "icon-sm")} 本地排版</span><span class="seg-desc">直接使用选中的照片排版，不产生生图费用，最快。</span></label>
              <label class="segment ${setup.renderer === "nervgate" ? "active" : ""}"><input type="radio" name="renderer" value="nervgate" ${setup.renderer === "nervgate" ? "checked" : ""}><span class="seg-title">${icon("spark", "icon-sm")} 模型生图</span><span class="seg-desc">调用所选生图提供方生成原图，再排版；可逐卡跳过。</span></label>
            </div>
          </section>

          <section class="panel card">
            <div class="panel-head"><div class="title-wrap"><span class="step-num">3</span><div><h2>模型与执行选项</h2><p>模型只作用于本次运行，不会修改服务端环境变量。</p></div></div></div>
            <div class="input-grid">
              <div class="field">
                <label>LLM 推理模型</label>
                <input class="input mono" name="model" list="model-options" value="${esc(setup.model)}" placeholder="例如 k3.1-pro" autocomplete="off">
                <datalist id="model-options">${modelOptions}</datalist>
                <span class="help">${catalog.configured_model ? `环境默认：${esc(catalog.configured_model)}` : "环境未配置默认模型，请填写接口支持的型号"}</span>
              </div>
              <div class="field">
                <label>生图提供方</label>
                <select class="select" name="image_provider" ${setup.renderer === "local" ? "disabled" : ""}>
                  <option value="nervgate" ${setup.imageProvider === "nervgate" ? "selected" : ""}>NervGate</option>
                  <option value="modelscope" ${setup.imageProvider === "modelscope" ? "selected" : ""}>ModelScope</option>
                  <option value="pollinations" ${setup.imageProvider === "pollinations" ? "selected" : ""}>Pollinations（仅文生图）</option>
                  <option value="cloudflare" ${setup.imageProvider === "cloudflare" ? "selected" : ""}>Cloudflare Workers AI</option>
                  <option value="comfyui" ${setup.imageProvider === "comfyui" ? "selected" : ""}>本地 ComfyUI</option>
                </select>
              </div>
              <div class="field" style="grid-column:1/-1">
                <label>生图模型</label>
                <input class="input mono" name="image_model" list="image-model-options" value="${esc(setup.imageModel)}" placeholder="例如 GPT-Image-2.5-Flare" ${setup.renderer === "local" ? "disabled" : ""} autocomplete="off">
                <datalist id="image-model-options">${imageModelOptions}</datalist>
                <span class="help">生图渲染逐卡生成原图；本地排版会禁用此字段。</span>
              </div>
            </div>
            <div class="switch-row">
              <div class="switch-copy"><strong>视觉复核</strong><small>逐卡调用视觉模型，产出回执；会增加耗时与费用。</small></div>
              <label class="switch"><input type="checkbox" name="visual_review" ${setup.visualReview ? "checked" : ""}><span></span></label>
            </div>
            <div class="switch-row">
              <div class="switch-copy"><strong>复核修正次数</strong><small>复核不通过时，允许累计修正的最大次数。</small></div>
              <input class="input mono" name="review_retries" type="number" min="0" max="10" value="${setup.retries}" style="width:82px;text-align:right">
            </div>
            <details style="margin-top:6px">
              <summary style="cursor:pointer;color:var(--muted);font-size:11.5px;padding:6px 0">高级：指定哪些卡片直接使用照片</summary>
              <div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:7px">
                ${Object.entries(CARD_LABELS).map(([kind, label]) => `<label style="display:flex;align-items:center;gap:5px;font-size:11px;color:var(--muted)"><input type="checkbox" name="photo_for" value="${kind}" ${setup.photoFor.includes(kind) ? "checked" : ""}> ${label}</label>`).join("")}
              </div>
            </details>
          </section>
        </div>

        <aside class="setup-aside">
          <section class="summary-card card">
            <div style="display:flex;align-items:center;justify-content:space-between"><h3>运行计划</h3><span class="chip blue">6 张卡</span></div>
            <div class="summary-meta">
              <div class="summary-row"><span class="k">分析模式</span><span class="v">${setup.analysis === "evidence" ? "证据（离线）" : "模型分析"}</span></div>
              <div class="summary-row"><span class="k">渲染</span><span class="v">${renderLabel(setup.renderer, setup.imageProvider)}</span></div>
              <div class="summary-row"><span class="k">推理模型</span><span class="v" style="max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(setup.model || "环境默认")}</span></div>
              <div class="summary-row"><span class="k">视觉复核</span><span class="v">${setup.visualReview ? `开启 · ${setup.retries} 次修正` : "关闭"}</span></div>
              <div class="summary-row"><span class="k">SKU</span><span class="v mono" style="font-size:10.5px">${esc(setup.sku || "—")}</span></div>
            </div>
            ${validity ? `<div class="summary-note">${icon("info", "icon-sm")} ${esc(validity)}</div>` : `<div class="summary-note">${icon("check", "icon-sm")} 输入已就绪。开始后会立即创建归档，并实时写入事件。</div>`}
            <button class="btn btn-primary run-cta" data-action="start" ${setup.starting || !setup.collector || !setup.sku ? "disabled" : ""}>${setup.starting ? `<span class="spinner" style="width:15px;height:15px;border-width:2px"></span> 启动中…` : `${icon("play", "icon-sm")} 开始生成`}</button>
            <div class="setup-steps">
              <div class="setup-step"><span class="n">1</span><span><strong>载入商品</strong><br>解析、选 SKU、落素材</span></div>
              <div class="setup-step"><span class="n">2</span><span><strong>规划卡片</strong><br>事实、文案、证据绑定</span></div>
              <div class="setup-step"><span class="n">3</span><span><strong>六卡并行</strong><br>参考 / 生成 / 排版</span></div>
              <div class="setup-step"><span class="n">4</span><span><strong>校验归档</strong><br>QA + 可选视觉复核</span></div>
            </div>
          </section>
          <section class="summary-card card">
            <h3>示例</h3>
            <p class="small muted" style="margin-top:6px">没有采集数据？直接打开 WPT 红色示例，或一键离线重跑。</p>
            <div style="display:flex;gap:7px;margin-top:11px;flex-wrap:wrap">
              <button class="btn btn-sm" data-action="open-run" data-id="sample-wpt-red">${icon("play", "icon-sm")} 查看 WPT</button>
              <button class="btn btn-sm" data-action="run-sample" data-id="sample-wpt-red">离线重跑</button>
            </div>
          </section>
        </aside>
      </div>`;
    bindDropzones();
  }

  function bindDropzones() {
    $$("[data-drop]").forEach((zone) => {
      const slot = zone.dataset.drop;
      const input = $(`#${slot}-file`);
      zone.addEventListener("click", (event) => {
        if (event.target.closest("[data-action='clear-upload']")) return;
        input?.click();
      });
      zone.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); input?.click(); }
      });
      ["dragenter", "dragover"].forEach((name) => zone.addEventListener(name, (event) => {
        event.preventDefault(); zone.classList.add("drag");
      }));
      ["dragleave", "drop"].forEach((name) => zone.addEventListener(name, (event) => {
        event.preventDefault(); zone.classList.remove("drag");
      }));
      zone.addEventListener("drop", (event) => {
        const file = event.dataTransfer?.files?.[0];
        if (file) readUpload(file, slot);
      });
    });
    $$("input[type=file]").forEach((input) => {
      input.addEventListener("change", () => {
        const file = input.files?.[0];
        if (file) readUpload(file, input.name.startsWith("collector") ? "collector" : "evidence");
      });
    });
  }

  async function readUpload(file, slot) {
    const setup = state.setup;
    if (!file.name.toLowerCase().endsWith(".json")) {
      setup.error = "请上传 .json 文件。";
      renderSetup();
      return;
    }
    if (file.size > 8 * 1024 * 1024) {
      setup.error = "文件超过 8 MB，请精简后再试。";
      renderSetup();
      return;
    }
    try {
      const data = JSON.parse(await file.text());
      if (slot === "collector") {
        if (!data || (typeof data !== "object")) throw new Error("collector 必须是 JSON 对象或数组");
        setup.collector = data;
        setup.fileName = file.name;
      } else {
        if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("evidence 必须是 JSON 对象");
        setup.evidence = data;
        setup.evidenceName = file.name;
      }
      setup.error = null;
      await inspectSetup();
    } catch (error) {
      setup.error = `读取失败：${error.message}`;
      renderSetup();
    }
  }

  async function inspectSetup() {
    const setup = state.setup;
    if (!setup?.collector) return;
    setup.inspecting = true;
    setup.error = null;
    renderSetup();
    try {
      setup.inspect = await api("/api/inspect", {
        method: "POST",
        body: JSON.stringify({ collector: setup.collector, evidence: setup.evidence }),
      });
      const offers = setup.inspect.offers || [];
      if (!setup.offer || !offers.some((item) => String(item.offer_id) === String(setup.offer))) {
        setup.offer = offers[0]?.offer_id ?? null;
      }
      const offer = currentOffer(setup);
      if (!setup.sku || !offer?.skus.some((item) => String(item.id) === String(setup.sku))) {
        setup.sku = offer?.skus?.[0]?.id ?? null;
      }
    } catch (error) {
      setup.inspect = null;
      setup.error = error.message;
    } finally {
      setup.inspecting = false;
      renderSetup();
    }
  }

  function setupBody(setup) {
    return {
      collector: setup.collector,
      evidence: setup.evidence,
      offer: setup.offer,
      sku: setup.sku,
      analysis: setup.analysis,
      model: setup.model,
      renderer: setup.renderer,
      image_provider: setup.imageProvider,
      image_model: setup.imageModel,
      visual_review: setup.visualReview,
      review_retries: Number(setup.retries) || 0,
      photo_for: setup.photoFor,
    };
  }

  async function startRun() {
    const setup = state.setup;
    if (!setup) return;
    const validity = setupValidity(setup);
    if (validity) {
      setup.error = validity;
      renderSetup();
      return;
    }
    setup.starting = true;
    setup.error = null;
    renderSetup();
    try {
      const view = await api("/api/runs", { method: "POST", body: JSON.stringify(setupBody(setup)) });
      state.setup = null;
      location.hash = `#/run/${encodeURIComponent(view.run_id)}`;
    } catch (error) {
      setup.starting = false;
      setup.error = error.message;
      renderSetup();
      toast(error.message, "error");
    }
  }

  // ---------- run view ----------
  function stepMetric(step) {
    const data = step.metrics || {};
    switch (step.id) {
      case "load_product": return `${data.assets || 0} 张素材 · ${data.sources || 0} 个来源`;
      case "plan_cards": return `${data.facts || 0} 条事实 · ${data.cards || 0} 张卡`;
      case "select_photos": return `${data.overrides || 0} 张卡已绑定素材`;
      case "render_card": return `${data.rendered || 0} / ${data.total || 0} 张已生成`;
      case "quality_check": return data.passed == null ? "等待质检" : `QA ${data.passed ? "通过" : "未通过"} · ${data.issues || 0} 个问题`;
      case "visual_review": return data.status ? `${REVIEW_STATUS[data.status] || data.status}${data.cards ? ` · ${data.cards} 张` : ""}` : "未启用";
      case "retry_review": return `${data.attempts || 0} 次修正`;
      case "finish": return data.status ? `归档 ${data.status}` : "等待归档";
      default: return "";
    }
  }

  function renderFlow(step) {
    return `<button class="flow-node status-${esc(step.status)}" data-action="open-step" data-id="${esc(step.id)}">
      <div class="fn-top"><span class="fn-index">${String(step.index + 1).padStart(2, "0")}</span>${pill(step.status)}</div>
      <div class="fn-title">${icon(STEP_ICONS[step.id] || "layers", "icon-sm")} ${esc(step.label)}</div>
      <div class="fn-metric">${esc(stepMetric(step))}</div>
      <div class="fn-foot"><span class="fn-time">${fmtDur(step.duration_ms)}</span><span class="fn-files">${step.files?.length || 0} 个产物</span></div>
    </button>`;
  }

  function phaseDot(phase) {
    return `<i class="${PHASES[phase]?.color || ""}" title="${esc(PHASES[phase]?.label || phase)}"></i>`;
  }

  function renderResultCard(card) {
    const done = card.status === "done";
    const phases = (card.phases || []).map((item) => phaseDot(item.key)).join("");
    return `<button class="result-card" data-action="open-card" data-id="${esc(card.kind)}">
      <span class="thumb">
        ${done && card.image_url ? `<img loading="lazy" src="${esc(card.image_url)}" alt="${esc(card.title)}">` : `<span class="thumb-empty">${icon("image", "icon-lg")}</span>`}
        <span class="thumb-badge">${esc(card.label)}</span>
      </span>
      <span class="rc-body">
        <span class="rc-kind">${esc(card.kind)}</span>
        <span class="rc-title">${esc(card.title || card.label)}</span>
        <span class="rc-lines">${esc((card.lines || []).join(" · ") || "暂无文案")}</span>
        <span class="rc-foot"><span class="rc-time">${fmtDur(card.duration_ms)}</span><span class="phase-dots">${phases}</span></span>
      </span>
    </button>`;
  }

  function gantt(view) {
    const cards = view.cards || [];
    const max = Math.max(view.duration_ms || 0, ...cards.map((item) => item.duration_ms || 0), 1);
    const ticks = [0, max / 2, max].map((value) => `<span>${value === 0 ? "0" : fmtDur(value)}</span>`).join("");
    return `<div class="gantt">
      <div class="gantt-axis"><span>卡片</span><div class="axis-track">${ticks}</div><span style="text-align:right">总耗时</span></div>
      ${cards.map((card) => {
        const phases = (card.phases || []).filter((item) => item.duration_ms > 0);
        const bars = phases.map((item) => {
          const left = Math.min(99, (item.offset_ms / max) * 100);
          const width = Math.max(1.5, (item.duration_ms / max) * 100);
          return `<span class="phase ${PHASES[item.key]?.color || ""}" style="left:${left}%;width:${width}%" title="${esc(PHASES[item.key]?.label || item.key)} · ${fmtDur(item.duration_ms)}"></span>`;
        }).join("");
        const fallback = !phases.length && card.duration_ms ? `<span class="phase phase-total" style="left:0;width:${Math.max(1.5, (card.duration_ms / max) * 100)}%"></span>` : "";
        return `<div class="gantt-row">
          <button class="gantt-label" data-action="open-card" data-id="${esc(card.kind)}"><span class="gl-title">${esc(card.label)} · ${esc(card.title)}</span><span class="gl-sub">${esc(card.kind)} · ${card.status === "done" ? "完成" : runStatus(card.status).label}</span></button>
          <div class="gantt-track">${bars}${fallback}${!phases.length && !card.duration_ms ? `<span class="no-timing">无耗时记录</span>` : ""}</div>
          <span class="gantt-total">${fmtDur(card.duration_ms)}</span>
        </div>`;
      }).join("")}
      <div class="legend">
        ${Object.entries(PHASES).map(([key, item]) => `<span><i class="${item.color}"></i>${item.label}</span>`).join("")}
        <span><i class="phase-total"></i>总耗时（无阶段记录）</span>
      </div>
    </div>`;
  }

  function fileIcon(file) {
    return `<span class="file-icon ${file.kind === "image" ? "img" : file.kind}">${icon(file.kind === "image" ? "image" : file.kind === "json" ? "file" : "file", "icon-sm")}</span>`;
  }

  function fileRow(file, stepLabel) {
    return `<tr>
      <td><div class="f-name">${fileIcon(file)}<button data-action="open-file" data-path="${esc(file.path)}" title="${esc(file.path)}">${esc(file.name)}</button></div></td>
      <td><span class="chip">${esc(stepLabel || file.step)}</span></td>
      <td class="f-size">${fmtBytes(file.size)}</td>
      <td class="f-actions"><a href="${esc(file.url)}" download="${esc(file.name)}" title="下载">${icon("download", "icon-sm")}</a></td>
    </tr>`;
  }

  function renderArtifacts(view) {
    const files = view.files || [];
    const images = files.filter(isImage).slice(0, 9);
    const steps = Object.fromEntries((view.steps || []).map((step) => [step.id, step.label]));
    const groups = {};
    files.forEach((file) => {
      const step = file.step || "overview";
      groups[step] = groups[step] || [];
      groups[step].push(file);
    });
    const table = Object.entries(groups).map(([step, rows]) => `
      <div class="drawer-section" style="margin-bottom:14px">
        <h3>${esc(steps[step] || (step === "overview" ? "其他产物" : step))} · ${rows.length}</h3>
        <table class="file-table"><thead><tr><th>文件</th><th>归属</th><th>大小</th><th></th></tr></thead><tbody>
          ${rows.slice(0, 40).map((file) => fileRow(file, steps[file.step] || file.step)).join("")}
        </tbody></table>
        ${rows.length > 40 ? `<p class="tiny muted" style="margin-top:6px">还有 ${rows.length - 40} 个文件未展示。</p>` : ""}
      </div>`).join("");
    return `<div class="artifact-layout">
      <div>
        <h3 style="font-size:11px;color:var(--faint);letter-spacing:.07em;text-transform:uppercase;margin-bottom:9px">图片预览</h3>
        ${images.length ? `<div class="gallery">${images.map((file) => `<button data-action="open-file" data-path="${esc(file.path)}"><img loading="lazy" src="${esc(file.url)}" alt="${esc(file.name)}"><span class="g-label">${esc(file.name)}</span></button>`).join("")}</div>` : `<div class="empty card">${icon("image")}<strong>还没有图片产物</strong><p>开始运行后会在这里出现。</p></div>`}
      </div>
      <div>
        <h3 style="font-size:11px;color:var(--faint);letter-spacing:.07em;text-transform:uppercase;margin-bottom:9px">全部文件</h3>
        <div style="max-height:420px;overflow:auto;padding-right:4px">${table || `<div class="empty">${icon("file")}<strong>没有归档文件</strong></div>`}</div>
      </div>
    </div>`;
  }

  function renderQA(view) {
    const issues = view.qa?.issues || [];
    const review = view.review || {};
    const reviewCards = review.cards || [];
    return `<div class="qa-grid">
      <div class="panel-box card">
        <div class="section-head" style="margin-bottom:8px"><div><h2 style="font-size:14px">确定性校验</h2><p>尺寸、文字、事实、卡片完整性。</p></div>${view.qa?.passed == null ? `<span class="chip">等待</span>` : view.qa.passed ? `<span class="chip green">通过</span>` : `<span class="chip red">${issues.length} 个问题</span>`}</div>
        ${issues.length ? issues.map((issue) => `<div class="issue"><span class="issue-kind">${esc(issue.kind || "set")}</span><div><div>${esc(issue.message || issue.code)}</div><div class="issue-code">${esc(issue.code || "")}</div></div></div>`).join("") : `<div class="notice info">${icon("check", "icon-sm")} 没有发现确定性问题。</div>`}
      </div>
      <div class="panel-box card">
        <div class="section-head" style="margin-bottom:8px"><div><h2 style="font-size:14px">视觉复核</h2><p>${review.model ? `模型 ${esc(review.model)}` : "未启用视觉复核"}</p></div>${review.status ? `<span class="pill ${review.status === "pass" ? "ok" : review.status === "review" ? "warn" : "neutral"}">${esc(REVIEW_STATUS[review.status] || review.status)}</span>` : `<span class="pill skip">未启用</span>`}</div>
        ${reviewCards.length ? reviewCards.map((row) => {
          const checks = row.checks || {};
          const dots = ["product", "copy", "layout"].map((key) => `<span class="check-dot ${esc(checks[key] || "missing")}" title="${key}: ${esc(checks[key] || "missing")}">${checks[key] === "pass" ? "✓" : checks[key] === "flag" ? "!" : "?"}</span>`).join("");
          return `<div class="review-row"><span class="chip">${esc(CARD_LABELS[row.kind] || row.kind)}</span><div><div style="display:flex;gap:5px;align-items:center">${dots}<span class="tiny muted">${esc((row.reasons || [])[0] || "")}</span></div></div>${row.decision === "pass" ? `<span class="chip green">通过</span>` : `<span class="chip amber">需复核</span>`}</div>`;
        }).join("") : `<div class="empty" style="padding:18px">${icon("shield")}<strong>没有复核回执</strong><p>新建任务时可开启视觉复核。</p></div>`}
        ${(review.pending || []).length ? `<p class="tiny muted" style="margin-top:8px">待复核：${esc(review.pending.join("、"))}</p>` : ""}
      </div>
    </div>`;
  }

  function renderConfig(view) {
    const config = view.config || {};
    const items = [
      ["分析模式", config.analysis === "evidence" ? "证据（离线）" : "模型分析"],
      ["渲染", renderLabel(config.renderer, config.image_provider)],
      ["推理模型", config.model || "环境默认"],
      ["生图提供方", config.image_provider || "—"],
      ["生图模型", config.image_model || "—"],
      ["视觉复核", config.visual_review ? "开启" : "关闭"],
      ["修正次数", config.review_retries ?? "—"],
      ["SKU", config.sku || "—"],
      ["Offer", config.offer || "—"],
    ];
    return `<div class="config-grid">${items.map(([key, value]) => `<div class="config-item"><div class="ck">${esc(key)}</div><div class="cv" title="${esc(value)}">${esc(value)}</div></div>`).join("")}</div>`;
  }

  function renderTimeline(view) {
    const timeline = view.timeline || [];
    if (!timeline.length) return `<div class="notice warn">${icon("alert", "icon-sm")} 这个归档没有本地事件。示例归档只保留产物和状态；新运行会记录真实耗时。</div>`;
    return `<div style="max-height:300px;overflow:auto"><table class="timeline-table"><tbody>
      ${timeline.filter((item) => !item.name.startsWith("card.") || item.name === "card.total").slice(0, 80).map((item) => `<tr><td class="mono">${esc(item.name)}</td><td class="mono">+${fmtDur(item.start_ms)}</td><td class="mono">${fmtDur(item.duration_ms)}</td><td>${pill(item.status)}</td></tr>`).join("")}
    </tbody></table></div>`;
  }

  function renderRun(view) {
    state.view = view;
    const cards = view.cards || [];
    const doneCards = cards.filter((card) => card.status === "done").length;
    const status = view.status === "complete" ? "done" : view.status;
    const reviewStatus = view.review?.status;
    const config = view.config || {};
    $("#view").innerHTML = `
      <div class="breadcrumb"><button data-action="home">${icon("arrow", "icon-sm")} 归档</button><span>/</span><span class="mono">${esc(view.run_id)}</span></div>
      <div class="run-head">
        <div>
          <h1>${esc(view.input?.title || "未命名运行")}</h1>
          <div class="run-id"><span>${esc(view.run_id)}</span><span>·</span><span>${esc(fmtDate(view.created_at))}</span><span>·</span><span>${view.read_only ? "只读示例" : "本地运行"}</span></div>
          <div class="run-status-line">
            ${pill(view.status)}
            <span class="chip">${config.analysis === "evidence" ? "证据模式" : "模型分析"}</span>
            <span class="chip">${renderLabel(config.renderer, config.image_provider)}</span>
            <span class="chip mono">${esc(config.model || "环境默认模型")}</span>
            <span class="chip">${doneCards}/${cards.length} 张卡</span>
          </div>
        </div>
        <div class="run-actions">
          ${runIsActive(view.status) ? `<span class="pill run">实时更新中</span>` : ""}
          <button class="btn btn-sm" data-action="refresh-run" data-id="${esc(view.run_id)}">${icon("refresh", "icon-sm")} 刷新</button>
          <button class="btn btn-sm btn-primary" data-action="new">${icon("spark", "icon-sm")} 新建</button>
        </div>
      </div>
      ${(view.warnings || []).length ? `<div class="warning-list">${view.warnings.map((text) => `<div class="notice ${text.includes("失败") ? "bad" : text.includes("没有") || text.includes("只读") ? "warn" : "info"}">${icon(text.includes("失败") ? "alert" : "info", "icon-sm")}<div>${esc(text)}</div></div>`).join("")}</div>` : ""}
      <div class="kpis">
        <div class="kpi card accent"><div class="label">总耗时</div><div class="value">${fmtDur(view.duration_ms)}</div><div class="sub">${view.events_available ? "来自本地事件流" : "归档未记录事件"}</div></div>
        <div class="kpi card"><div class="label">卡片完成</div><div class="value">${doneCards}<span style="font-size:13px;color:var(--faint);font-weight:500"> / ${cards.length}</span></div><div class="sub">${cards.length ? cards.map((card) => fmtDur(card.duration_ms)).filter((value) => value !== "—").length : 0} 张有耗时</div></div>
        <div class="kpi card ${view.qa?.passed ? "ok" : ""}"><div class="label">确定性 QA</div><div class="value">${view.qa?.passed == null ? "—" : view.qa.passed ? "通过" : "未通过"}</div><div class="sub">${view.qa?.issues?.length || 0} 个问题</div></div>
        <div class="kpi card"><div class="label">视觉复核</div><div class="value" style="font-size:19px">${esc(REVIEW_STATUS[reviewStatus] || (reviewStatus ? reviewStatus : "未启用"))}</div><div class="sub">${view.review?.model ? esc(view.review.model) : "未调用视觉模型"}</div></div>
      </div>

      <section class="section">
        <div class="section-head"><div><h2>流水线</h2><p>${view.events_available ? "点击任意节点查看产出文件、指标和执行细节。" : "这个归档没有事件流，节点状态由产物推断。"}</p></div></div>
        <div class="flow">${(view.steps || []).map(renderFlow).join("")}</div>
      </section>

      <section class="section">
        <div class="section-head"><div><h2>并行卡片生产线</h2><p>同一时间轴上展开每张卡的选参考、生成、合成、排版与复核；总耗时与阶段条都来自事件流。</p></div><div class="section-actions"><span class="chip blue">${cards.length} 条 lane</span></div></div>
        <div class="panel-box card">${cards.length ? gantt(view) : `<div class="empty">${icon("layers")}<strong>还没有卡片</strong><p>规划阶段完成后会显示六条并行产线。</p></div>`}</div>
      </section>

      <section class="section">
        <div class="section-head"><div><h2>成图</h2><p>点击卡片查看大图、文案、阶段耗时、QA 与复核回执。</p></div></div>
        ${cards.length ? `<div class="card-grid">${cards.map(renderResultCard).join("")}</div>` : `<div class="empty card">${icon("image")}<strong>还没有成图</strong></div>`}
      </section>

      <section class="section">
        <div class="section-head"><div><h2>产物</h2><p>所有归档文件都可以预览或下载；JSON 会在侧边抽屉里格式化展示。</p></div><div class="section-actions"><span class="chip">${(view.files || []).length} 个文件</span></div></div>
        ${renderArtifacts(view)}
      </section>

      <section class="section">
        <div class="section-head"><div><h2>质量与复核</h2><p>确定性检查与视觉模型回执并排查看。</p></div></div>
        ${renderQA(view)}
      </section>

      <section class="section">
        <div class="section-head"><div><h2>运行配置</h2><p>本次运行实际使用的模型、模式和选项。</p></div></div>
        <div class="panel-box card">${renderConfig(view)}</div>
      </section>

      <section class="section">
        <details>
          <summary style="cursor:pointer;color:var(--muted);font-size:12px;font-weight:600">事件时间线</summary>
          <div class="panel-box card" style="margin-top:10px">${renderTimeline(view)}</div>
        </details>
      </section>`;
    renderRail();
    if (runIsActive(view.status)) startPoll();
    else stopPoll();
  }

  // ---------- drawer ----------
  function drawerShell(title, subtitle, body) {
    return `<div class="drawer" data-drawer>
      <div class="drawer-backdrop" data-action="close-drawer"></div>
      <section class="drawer-panel" role="dialog" aria-modal="true" aria-label="${esc(title)}">
        <div class="drawer-head"><div><h2>${esc(title)}</h2><div class="sub">${esc(subtitle)}</div></div><button class="drawer-close" data-action="close-drawer" aria-label="关闭">${icon("x")}</button></div>
        <div class="drawer-body" id="drawer-content">${body}</div>
      </section>
    </div>`;
  }

  function openDrawer(payload) {
    state.drawer = payload;
    $("#drawer-root").innerHTML = drawerShell(payload.title || "", payload.subtitle || "", payload.body || "");
    document.body.style.overflow = "hidden";
    if (payload.after) payload.after();
  }

  function closeDrawer() {
    state.drawer = null;
    $("#drawer-root").innerHTML = "";
    document.body.style.overflow = "";
  }

  function openStep(id) {
    const view = state.view;
    const step = (view?.steps || []).find((item) => item.id === id);
    if (!step) return;
    const files = step.files || [];
    const metrics = Object.entries(step.metrics || {}).filter(([, value]) => value !== null && value !== undefined && value !== "");
    const body = `
      <div class="drawer-section"><div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">${pill(step.status)}<span class="chip mono">${fmtDur(step.duration_ms)}</span><span class="chip">${files.length} 个产物</span>${step.cache_status ? `<span class="chip ${step.cache_status === "hit" ? "green" : "amber"}">cache ${esc(step.cache_status)}</span>` : ""}</div><p class="muted" style="margin-top:10px;font-size:12.5px">${esc(step.description)}</p></div>
      ${metrics.length ? `<div class="drawer-section"><h3>指标</h3><div class="drawer-meta">${metrics.map(([key, value]) => `<div class="m"><div class="k">${esc(key)}</div><div class="v">${esc(value)}</div></div>`).join("")}</div></div>` : ""}
      ${id === "render_card" && (view.cards || []).length ? `<div class="drawer-section"><h3>本轮卡片</h3><div class="drawer-list">${view.cards.map((card) => `<button class="drawer-file" data-action="open-card" data-id="${esc(card.kind)}"><span class="file-icon img">${icon("image", "icon-sm")}</span><span class="df-name">${esc(card.label)} · ${esc(card.title)}</span><span class="df-size">${fmtDur(card.duration_ms)}</span></button>`).join("")}</div></div>` : ""}
      <div class="drawer-section"><h3>产出文件</h3>${files.length ? `<div class="drawer-list">${files.map((file) => `<button class="drawer-file" data-action="open-file" data-path="${esc(file.path)}">${fileIcon(file)}<span class="df-name">${esc(file.path)}</span><span class="df-size">${fmtBytes(file.size)}</span></button>`).join("")}</div>` : `<div class="empty" style="padding:18px">${icon("file")}<strong>没有文件</strong></div>`}</div>`;
    openDrawer({ title: step.label, subtitle: `步骤 ${String(step.index + 1).padStart(2, "0")} · ${step.id}`, body });
  }

  function openCard(kind) {
    const view = state.view;
    const card = (view?.cards || []).find((item) => item.kind === kind);
    if (!card) return;
    const phases = card.phases || [];
    const phaseMax = Math.max(...phases.map((item) => item.duration_ms), card.duration_ms || 0, 1);
    const review = card.review;
    const body = `
      ${card.image_url ? `<div class="drawer-section"><div class="drawer-image"><img src="${esc(card.image_url)}" alt="${esc(card.title)}"></div></div>` : `<div class="notice warn">${icon("alert", "icon-sm")} 这张卡还没有成图。</div>`}
      <div class="drawer-section"><div style="display:flex;gap:7px;align-items:center;flex-wrap:wrap">${pill(card.status)}<span class="chip">${esc(card.label)}</span><span class="chip mono">${fmtDur(card.duration_ms)}</span>${card.attempts ? `<span class="chip amber">${card.attempts} 次修正</span>` : ""}</div><h2 style="font-size:18px;margin-top:12px">${esc(card.title)}</h2><p class="muted" style="margin-top:4px;font-size:12px">${esc((card.lines || []).join(" · "))}</p></div>
      <div class="drawer-section"><h3>卡片信息</h3><div class="drawer-meta">
        <div class="m"><div class="k">kind</div><div class="v">${esc(card.kind)}</div></div>
        <div class="m"><div class="k">asset</div><div class="v" title="${esc(card.asset_id)}">${esc(card.asset_id || "—")}</div></div>
        <div class="m"><div class="k">facts</div><div class="v">${(card.fact_ids || []).length} 条</div></div>
      </div></div>
      <div class="drawer-section"><h3>阶段耗时</h3>${phases.length ? `<div class="phase-list">${phases.map((phase) => `<div class="phase-row"><span>${esc(PHASES[phase.key]?.label || phase.key)}</span><span class="bar"><i class="${PHASES[phase.key]?.color || ""}" style="width:${Math.max(1, (phase.duration_ms / phaseMax) * 100)}%"></i></span><span class="t">${fmtDur(phase.duration_ms)}</span></div>`).join("")}</div>` : `<div class="notice info">${icon("info", "icon-sm")} 这张卡没有阶段级事件，只显示总耗时。</div>`}</div>
      ${review ? `<div class="drawer-section"><h3>视觉复核</h3><div style="display:flex;gap:7px;align-items:center;flex-wrap:wrap"><span class="chip ${review.decision === "pass" ? "green" : "amber"}">${review.decision === "pass" ? "通过" : "需复核"}</span>${review.model ? `<span class="chip mono">${esc(review.model)}</span>` : ""}<div class="review-checks">${["product", "copy", "layout"].map((key) => `<span class="check-dot ${esc(review.checks?.[key] || "missing")}">${review.checks?.[key] === "pass" ? "✓" : review.checks?.[key] === "flag" ? "!" : "?"}</span>`).join("")}</div></div>${(review.reasons || []).map((reason) => `<p class="review-reason">${esc(reason)}</p>`).join("")}</div>` : ""}
      ${(card.qa_issues || []).length ? `<div class="drawer-section"><h3>QA 问题</h3>${card.qa_issues.map((issue) => `<div class="issue"><span class="issue-kind">${esc(issue.kind || "set")}</span><div><div>${esc(issue.message || issue.code)}</div><div class="issue-code">${esc(issue.code || "")}</div></div></div>`).join("")}</div>` : ""}
      <div class="drawer-section"><h3>文件</h3>${(card.files || []).length ? `<div class="drawer-list">${card.files.map((file) => `<button class="drawer-file" data-action="open-file" data-path="${esc(file.path)}">${fileIcon(file)}<span class="df-name">${esc(file.path)}</span><span class="df-size">${fmtBytes(file.size)}</span></button>`).join("")}</div>` : `<div class="empty" style="padding:18px">${icon("file")}<strong>没有文件</strong></div>`}</div>`;
    openDrawer({ title: `${card.label} · ${card.title}`, subtitle: `${card.kind} · ${card.status}`, body });
  }

  async function openFile(path) {
    const view = state.view;
    const file = (view?.files || []).find((item) => item.path === path);
    if (!file) return;
    const subtitle = `${file.path} · ${fmtBytes(file.size)}`;
    if (isImage(file)) {
      openDrawer({ title: file.name, subtitle, body: `<div class="drawer-section"><div class="drawer-image"><img src="${esc(file.url)}" alt="${esc(file.name)}"></div></div><div class="drawer-section"><a class="btn btn-sm" href="${esc(file.url)}" download="${esc(file.name)}">${icon("download", "icon-sm")} 下载原图</a></div>` });
      return;
    }
    openDrawer({ title: file.name, subtitle, body: `<div class="loading"><span class="spinner"></span><span>读取文件…</span></div>` });
    try {
      const response = await fetch(file.url);
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
      const text = await response.text();
      let content;
      if (isJson(file)) {
        try { content = `<pre class="code">${esc(JSON.stringify(JSON.parse(text), null, 2))}</pre>`; }
        catch { content = `<pre class="code">${esc(text)}</pre>`; }
      } else {
        content = `<pre class="code">${esc(text)}</pre>`;
      }
      const box = $("#drawer-content");
      if (box) box.innerHTML = `<div class="drawer-section">${content}</div><div class="drawer-section"><a class="btn btn-sm" href="${esc(file.url)}" download="${esc(file.name)}">${icon("download", "icon-sm")} 下载文件</a></div>`;
    } catch (error) {
      const box = $("#drawer-content");
      if (box) box.innerHTML = `<div class="error-box">${icon("alert", "icon-sm")} ${esc(error.message)}</div>`;
    }
  }

  // ---------- polling / routing ----------
  function stopPoll() {
    if (state.poll) clearInterval(state.poll);
    state.poll = null;
  }

  function startPoll() {
    stopPoll();
    if (!state.view || !runIsActive(state.view.status)) return;
    const id = state.view.run_id;
    state.poll = setInterval(async () => {
      if (state.drawer) return;
      try {
        const view = await api(`/api/runs/${encodeURIComponent(id)}`);
        if (!state.view || state.view.run_id !== id) return;
        if (view.version === state.view.version) return;
        const scroll = window.scrollY;
        renderRun(view);
        window.scrollTo(0, scroll);
      } catch { /* transient server restart */ }
    }, 1600);
  }

  async function openRun(id) {
    stopPoll();
    setLoading();
    try {
      const view = await api(`/api/runs/${encodeURIComponent(id)}`);
      state.view = view;
      document.title = `${view.input?.title || view.run_id} · Pipeline Studio`;
      renderRun(view);
    } catch (error) {
      renderError("无法打开这个归档", error.message);
    }
  }

  async function route() {
    const token = ++state.routeToken;
    const hash = location.hash.replace(/^#/, "") || "/";
    closeDrawer();
    try {
      await ensureCatalog();
      if (token !== state.routeToken) return;
      if (hash === "/new") {
        if (!state.setup) state.setup = newSetup();
        renderSetup();
        document.title = "新建任务 · Pipeline Studio";
        return;
      }
      const match = hash.match(/^\/run\/(.+)$/);
      if (match) {
        await openRun(decodeURIComponent(match[1]));
        return;
      }
      await loadRuns();
      if (token !== state.routeToken) return;
      renderHome();
      document.title = "Ozon Pipeline Studio";
    } catch (error) {
      if (token === state.routeToken) renderError("页面加载失败", error.message);
    }
  }

  // ---------- events ----------
  document.addEventListener("click", async (event) => {
    const target = event.target.closest("[data-action]");
    if (!target) return;
    const action = target.dataset.action;
    const id = target.dataset.id;
    if (action === "home") { location.hash = "#/"; return; }
    if (action === "new") { state.setup = newSetup(); location.hash = "#/new"; return; }
    if (action === "open-run") { location.hash = `#/run/${encodeURIComponent(id)}`; return; }
    if (action === "open-step") { openStep(id); return; }
    if (action === "open-card") { openCard(id); return; }
    if (action === "open-file") { openFile(target.dataset.path); return; }
    if (action === "close-drawer") { closeDrawer(); return; }
    if (action === "refresh-home") {
      await loadRuns(); renderHome(); toast("归档已刷新", "success"); return;
    }
    if (action === "refresh-run") {
      await openRun(id); toast("运行数据已刷新", "success"); return;
    }
    if (action === "start") { startRun(); return; }
    if (action === "clear-upload") {
      event.stopPropagation();
      const slot = target.dataset.slot;
      state.setup[slot] = null;
      state.setup[slot === "collector" ? "fileName" : "evidenceName"] = null;
      if (slot === "collector") { state.setup.inspect = null; state.setup.sku = null; state.setup.offer = null; }
      renderSetup();
      return;
    }
    if (action === "run-sample") {
      const button = target;
      button.disabled = true;
      button.innerHTML = `<span class="spinner" style="width:13px;height:13px;border-width:2px"></span> 启动中`;
      try {
        const view = await api(`/api/samples/${encodeURIComponent(id)}/run`, { method: "POST", body: "{}" });
        toast("示例任务已启动", "success");
        location.hash = `#/run/${encodeURIComponent(view.run_id)}`;
      } catch (error) {
        toast(error.message, "error");
        button.disabled = false;
        button.innerHTML = `${icon("play", "icon-sm")} 离线重跑`;
      }
      return;
    }
  });

  document.addEventListener("change", (event) => {
    const setup = state.setup;
    if (!setup) return;
    const target = event.target;
    const name = target.name;
    if (!name) return;
    if (name === "analysis") { setup.analysis = target.value; setup.error = null; renderSetup(); return; }
    if (name === "renderer") { setup.renderer = target.value; setup.error = null; renderSetup(); return; }
    if (name === "offer") {
      setup.offer = target.value;
      const offer = currentOffer(setup);
      setup.sku = offer?.skus?.[0]?.id ?? null;
      renderSetup(); return;
    }
    if (name === "sku") { setup.sku = target.value; return; }
    if (name === "model") { setup.model = target.value; return; }
    if (name === "image_provider") { setup.imageProvider = target.value; return; }
    if (name === "image_model") { setup.imageModel = target.value; return; }
    if (name === "visual_review") { setup.visualReview = target.checked; return; }
    if (name === "review_retries") { setup.retries = target.value; return; }
    if (name === "photo_for") {
      setup.photoFor = $$('input[name="photo_for"]:checked').map((item) => item.value);
      return;
    }
  });

  document.addEventListener("input", (event) => {
    const setup = state.setup;
    if (!setup) return;
    const name = event.target.name;
    if (name === "model") setup.model = event.target.value;
    if (name === "image_model") setup.imageModel = event.target.value;
    if (name === "review_retries") setup.retries = event.target.value;
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && state.drawer) closeDrawer();
  });

  window.addEventListener("hashchange", route);
  window.addEventListener("beforeunload", stopPoll);

  (async () => {
    try {
      await ensureCatalog();
      await loadRuns();
      await route();
    } catch (error) {
      renderError("本地服务不可用", error.message);
    }
  })();
})();
