(function () {
  const closest = (target, selector) => {
    if (!target) return null;
    if (target instanceof Element) return target.closest(selector);
    if (target.parentElement) return target.parentElement.closest(selector);
    return null;
  };

  const isMobile = () => window.matchMedia && window.matchMedia("(max-width: 1024px)").matches;
  const qs = (sel, root) => (root || document).querySelector(sel);
  const qsa = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  const toNumber = (raw) => {
    if (!raw) return null;
    const text = String(raw).replace(/,/g, "");
    const match = text.match(/-?\d+(\.\d+)?/);
    if (!match) return null;
    const value = Number(match[0]);
    return Number.isFinite(value) ? value : null;
  };

  const parseISO = (raw) => {
    if (!raw) return null;
    const text = String(raw).trim();
    if (!text) return null;
    const normalized = text.endsWith("Z") ? text.slice(0, -1) + "+00:00" : text;
    const d = new Date(normalized);
    return Number.isNaN(d.getTime()) ? null : d;
  };

  const diffDays = (future, now) => {
    const ms = future.getTime() - now.getTime();
    return Math.floor(ms / 86400000);
  };

  const setBadge = (el, type, text) => {
    if (!el) return;
    el.classList.remove("badge-ok", "badge-warn", "badge-danger", "badge-soft", "badge-lake");
    if (type === "ok") el.classList.add("badge-ok");
    else if (type === "warn") el.classList.add("badge-warn");
    else if (type === "danger") el.classList.add("badge-danger");
    else if (type === "lake") el.classList.add("badge-lake");
    else el.classList.add("badge-soft");
    el.textContent = text;
  };

  // Global layout width toggle (normal 1180px / wide)
  (function () {
    const key = "ops_layout_width";
    const toggle = document.getElementById("layoutWidthToggle");
    const apply = (value) => {
      const isWide = value === "wide";
      document.body.classList.toggle("layout-wide", isWide);
      if (toggle) toggle.setAttribute("aria-pressed", isWide ? "true" : "false");
    };

    const initial = window.localStorage.getItem(key) || "normal";
    apply(initial);

    if (!toggle) return;
    toggle.addEventListener("click", () => {
      const current = window.localStorage.getItem(key) || "normal";
      const next = current === "wide" ? "normal" : "wide";
      window.localStorage.setItem(key, next);
      apply(next);
    });
  })();

  // Global sans-serif font switcher (Arial default <-> Microsoft YaHei)
  (function () {
    const key = "ops_font_sans";
    const buttons = qsa("[data-font-choice]");
    const applyFont = (mode) => {
      const normalized = mode === "yahei" ? "yahei" : "arial";
      document.documentElement.setAttribute("data-font-sans", normalized);
      buttons.forEach((btn) => {
        const active = btn.getAttribute("data-font-choice") === normalized;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      });
    };

    let saved = "arial";
    try {
      saved = window.localStorage.getItem(key) || "arial";
    } catch (_) {
      saved = "arial";
    }
    applyFont(saved);

    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const choice = btn.getAttribute("data-font-choice") === "yahei" ? "yahei" : "arial";
        try {
          window.localStorage.setItem(key, choice);
        } catch (_) {}
        applyFont(choice);
      });
    });
  })();

  // Sidebar collapse (desktop) + drawer (mobile) with ARIA state sync
  (function () {
    const sidebarToggle = document.getElementById("sidebarToggle");
    const drawerToggle = document.getElementById("drawerToggle");
    const storageKey = "ops_sidebar_collapsed";

    const setCollapsed = (collapsed) => {
      document.body.classList.toggle("sidebar-collapsed", !!collapsed);
      if (sidebarToggle) sidebarToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
      window.localStorage.setItem(storageKey, collapsed ? "1" : "0");
    };

    const setDrawerOpen = (open) => {
      document.body.classList.toggle("sidebar-drawer-open", !!open);
      if (drawerToggle) drawerToggle.setAttribute("aria-expanded", open ? "true" : "false");
    };

    const initialCollapsed = window.localStorage.getItem(storageKey) === "1";
    setCollapsed(initialCollapsed);

    if (sidebarToggle) {
      sidebarToggle.addEventListener("click", () => {
        if (isMobile()) {
          setDrawerOpen(false);
          return;
        }
        const collapsed = !document.body.classList.contains("sidebar-collapsed");
        setCollapsed(collapsed);
      });
    }

    if (drawerToggle) {
      drawerToggle.addEventListener("click", () => {
        const open = !document.body.classList.contains("sidebar-drawer-open");
        setDrawerOpen(open);
      });
    }

    document.addEventListener("click", (event) => {
      if (!isMobile()) return;
      const close = closest(event.target, "[data-drawer-close]");
      if (close) setDrawerOpen(false);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && document.body.classList.contains("sidebar-drawer-open")) {
        setDrawerOpen(false);
        if (drawerToggle) drawerToggle.focus();
      }
    });
  })();

  // Clipboard copy (resource id etc.)
  const copy = async (text) => {
    if (!text) return false;

    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) {
      // fall through to legacy method
    }

    try {
      const input = document.createElement("textarea");
      input.value = text;
      input.setAttribute("readonly", "readonly");
      input.style.position = "fixed";
      input.style.top = "-1000px";
      input.style.opacity = "0";
      document.body.appendChild(input);
      input.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(input);
      return ok;
    } catch (_) {
      return false;
    }
  };

  const flash = (button, text) => {
    const prev = button.textContent;
    button.textContent = text;
    window.setTimeout(() => {
      button.textContent = prev;
    }, 1100);
  };

  document.addEventListener("click", (event) => {
    const button = closest(event.target, "[data-copy]");
    if (!button) return;

    const text = button.getAttribute("data-copy") || "";
    copy(text).then((ok) => flash(button, ok ? "已复制" : "复制失败"));
  });

  // Generic vendor status badges (works on any page)
  document.querySelectorAll("[data-vendor-status]").forEach((el) => {
    const raw = (el.textContent || "").trim().toLowerCase();
    if (raw.includes("ok") || raw.includes("success")) setBadge(el, "ok", el.textContent || "ok");
    else if (raw.includes("warn")) setBadge(el, "warn", el.textContent || "warn");
    else if (raw.includes("error") || raw.includes("fail")) setBadge(el, "danger", el.textContent || "error");
    else setBadge(el, "soft", el.textContent || "pending");
  });

  // Generic low-balance card highlight (works on both dashboard and assets pages)
  document.querySelectorAll("[data-balance-key][data-balance]").forEach((card) => {
    const bal = card.getAttribute("data-balance") || "";
    const value = toNumber(bal);
    if (value != null && value < 50) {
      card.classList.add("is-low-balance");
    }
  });

  // Toggle switches (submit "true"/"false" via hidden inputs)
  const syncSwitch = (switchEl) => {
    const key = switchEl.getAttribute("data-toggle-key") || "";
    const input = key ? document.querySelector(`[data-toggle-input="${key}"]`) : null;
    const pressed = switchEl.getAttribute("aria-pressed") === "true";
    switchEl.classList.toggle("is-on", pressed);
    const text = switchEl.querySelector("[data-switch-text]");
    if (text) text.textContent = pressed ? "启用" : "关闭";
    if (input) input.value = pressed ? "true" : "false";
  };

  document.querySelectorAll("[data-toggle-key]").forEach((switchEl) => syncSwitch(switchEl));

  document.addEventListener("click", (event) => {
    const switchEl = closest(event.target, "[data-toggle-key]");
    if (!switchEl) return;
    const pressed = switchEl.getAttribute("aria-pressed") === "true";
    switchEl.setAttribute("aria-pressed", pressed ? "false" : "true");
    syncSwitch(switchEl);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const switchEl = closest(event.target, "[data-toggle-key]");
    if (!switchEl) return;
    event.preventDefault();
    const pressed = switchEl.getAttribute("aria-pressed") === "true";
    switchEl.setAttribute("aria-pressed", pressed ? "false" : "true");
    syncSwitch(switchEl);
  });

  // Unified confirm + loading state handler so cancelling confirm never locks buttons
  document.addEventListener("submit", (event) => {
    const form = event.target && event.target.tagName === "FORM" ? event.target : null;
    if (!form) return;

    const confirmMessage = form.getAttribute("data-confirm");
    if (confirmMessage && !window.confirm(confirmMessage)) {
      event.preventDefault();
      event.stopPropagation();
      return;
    }

    if (form.hasAttribute("data-loading-form")) {
      form.querySelectorAll("button").forEach((button) => {
        if (button.hasAttribute("data-loading-button")) {
          button.classList.add("is-loading");
        }
        button.disabled = true;
      });
    }
  });

  // Dashboard widget layout (stored in localStorage, supports 5:7 asymmetric spans)
  (function () {
    const grid = qs("[data-dashboard-grid]");
    if (!grid) return;

    const pageKey = (grid.getAttribute("data-dashboard-key") || "dashboard").trim() || "dashboard";
    const storageKey = `ops_dashboard_layout_v1:${pageKey}`;
    const allowedSpans = new Set(["3", "4", "5", "6", "7", "8", "12"]);

    const getSpan = (el) => {
      const match = Array.from(el.classList).find((c) => c.startsWith("bento-span-"));
      if (!match) return "3";
      const v = match.replace("bento-span-", "");
      return allowedSpans.has(v) ? v : "3";
    };

    const setSpan = (el, span) => {
      Array.from(el.classList)
        .filter((c) => c.startsWith("bento-span-"))
        .forEach((c) => el.classList.remove(c));
      const s = allowedSpans.has(String(span)) ? String(span) : "3";
      if (s !== "3") el.classList.add(`bento-span-${s}`);
    };

    const save = () => {
      const cards = qsa(".bento-card[data-widget]", grid);
      const order = cards.map((c) => c.getAttribute("data-widget") || "").filter(Boolean);
      const spans = {};
      const hidden = {};
      cards.forEach((c) => {
        const id = c.getAttribute("data-widget") || "";
        if (!id) return;
        spans[id] = getSpan(c);
        hidden[id] = c.classList.contains("widget-hidden") ? 1 : 0;
      });
      window.localStorage.setItem(storageKey, JSON.stringify({ order, spans, hidden }));
    };

    const load = () => {
      try {
        const raw = window.localStorage.getItem(storageKey);
        if (!raw) return null;
        const obj = JSON.parse(raw);
        if (!obj || typeof obj !== "object") return null;
        return obj;
      } catch (_) {
        return null;
      }
    };

    const applyLayout = (layout) => {
      if (!layout) return;
      const cards = qsa(".bento-card[data-widget]", grid);
      const map = new Map(cards.map((c) => [c.getAttribute("data-widget"), c]));

      const order = Array.isArray(layout.order) ? layout.order : [];
      order.forEach((id) => {
        const el = map.get(id);
        if (el) grid.appendChild(el);
      });
      cards.forEach((c) => {
        if (c.parentElement !== grid) grid.appendChild(c);
      });

      const spans = layout.spans && typeof layout.spans === "object" ? layout.spans : {};
      const hidden = layout.hidden && typeof layout.hidden === "object" ? layout.hidden : {};
      qsa(".bento-card[data-widget]", grid).forEach((el) => {
        const id = el.getAttribute("data-widget") || "";
        if (id && spans[id]) setSpan(el, spans[id]);
        if (id && hidden[id]) el.classList.add("widget-hidden");
        else el.classList.remove("widget-hidden");
      });
    };

    applyLayout(load());

    const ensureTools = (card) => {
      let tools = card.querySelector(".widget-tools");
      if (!tools) {
        tools = document.createElement("div");
        tools.className = "widget-tools";
        tools.innerHTML = `
          <div class="widget-tools-left">
            <span class="widget-handle" title="拖拽移动">⋮⋮ 拖拽</span>
            <span class="muted" style="font-size:12px;">调整区块</span>
          </div>
          <div class="widget-tools-right">
            <button class="btn btn-ghost btn-xs" type="button" data-span="3">S</button>
            <button class="btn btn-ghost btn-xs" type="button" data-span="5">5栏</button>
            <button class="btn btn-ghost btn-xs" type="button" data-span="7">7栏</button>
            <button class="btn btn-ghost btn-xs" type="button" data-span="12">全宽</button>
            <button class="btn btn-ghost btn-xs" type="button" data-hide="1">隐藏</button>
          </div>
        `;
        card.insertBefore(tools, card.firstChild);
      }
      const hideBtn = tools.querySelector("button[data-hide]");
      if (hideBtn) {
        hideBtn.textContent = card.classList.contains("widget-hidden") ? "显示" : "隐藏";
      }
    };

    const setEditMode = (on) => {
      document.body.classList.toggle("dashboard-edit", !!on);
      qsa(".bento-card[data-widget]", grid).forEach((card) => {
        ensureTools(card);
        card.setAttribute("draggable", on ? "true" : "false");
      });
    };

    let editing = false;
    const editBtn = qs("[data-dashboard-edit-toggle]");
    const resetBtn = qs("[data-dashboard-reset]");
    if (editBtn) {
      editBtn.addEventListener("click", () => {
        editing = !editing;
        setEditMode(editing);
        editBtn.textContent = editing ? "完成布局" : "自定义布局";
        if (!editing) save();
      });
    }
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        if (!window.confirm("确定要重置当前页面布局吗？")) return;
        window.localStorage.removeItem(storageKey);
        window.location.reload();
      });
    }

    grid.addEventListener("click", (event) => {
      const spanBtn = closest(event.target, "button[data-span]");
      if (spanBtn) {
        const card = closest(spanBtn, ".bento-card[data-widget]");
        if (!card) return;
        setSpan(card, spanBtn.getAttribute("data-span") || "3");
        save();
        return;
      }
      const hideBtn = closest(event.target, "button[data-hide]");
      if (hideBtn) {
        const card = closest(hideBtn, ".bento-card[data-widget]");
        if (!card) return;
        const hidden = card.classList.toggle("widget-hidden");
        hideBtn.textContent = hidden ? "显示" : "隐藏";
        save();
        return;
      }
    });

    let draggedId = "";
    grid.addEventListener("dragstart", (event) => {
      const card = closest(event.target, ".bento-card[data-widget]");
      if (!card || !document.body.classList.contains("dashboard-edit")) return;
      draggedId = card.getAttribute("data-widget") || "";
      card.classList.add("dragging");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", draggedId);
      }
    });

    grid.addEventListener("dragend", (event) => {
      const card = closest(event.target, ".bento-card[data-widget]");
      if (card) card.classList.remove("dragging");
      draggedId = "";
      save();
    });

    grid.addEventListener("dragover", (event) => {
      if (!document.body.classList.contains("dashboard-edit")) return;
      event.preventDefault();
      const over = closest(event.target, ".bento-card[data-widget]");
      if (!over) return;
      const dragging = draggedId ? qs(`.bento-card[data-widget="${draggedId}"]`, grid) : null;
      if (!dragging || dragging === over) return;

      const rect = over.getBoundingClientRect();
      const before = event.clientY < rect.top + rect.height / 2;
      if (before) grid.insertBefore(dragging, over);
      else grid.insertBefore(dragging, over.nextSibling);
    });
  })();

  // Assets page enhancement (filters, column autofit, detail modal, price query, export)
  (function () {
    const table = document.getElementById("assetsTable");
    if (!table) return;

    const tableWrap = closest(table, ".table-wrap") || table.parentElement;
    const colEls = Array.from(table.querySelectorAll("colgroup col[data-col]"));
    const colByKey = new Map(colEls.map((c) => [c.getAttribute("data-col"), c]));
    const emptyFilterRow = document.getElementById("assetsEmptyFilterRow");

    const debounce = (fn, wait) => {
      let t = 0;
      return (...args) => {
        window.clearTimeout(t);
        t = window.setTimeout(() => fn(...args), wait);
      };
    };

    const parsePx = (v) => {
      const n = Number(String(v || "").replace("px", ""));
      return Number.isFinite(n) ? n : 0;
    };

    const measure = (() => {
      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d");
      const cache = new Map();

      const fontOf = (el) => {
        const cs = window.getComputedStyle(el);
        return `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
      };

      const letterSpacingOf = (el) => {
        const cs = window.getComputedStyle(el);
        const ls = cs.letterSpacing;
        return ls && ls.endsWith("px") ? parsePx(ls) : 0;
      };

      const textWidth = (text, sampleEl) => {
        const t = String(text || "");
        if (!t || !ctx) return 0;
        const font = fontOf(sampleEl);
        const ls = letterSpacingOf(sampleEl);
        const key = `${font}|${ls}|${t}`;
        const hit = cache.get(key);
        if (hit != null) return hit;
        ctx.font = font;
        const raw = ctx.measureText(t).width;
        const spaced = ls > 0 ? raw + ls * Math.max(0, t.length - 1) : raw;
        cache.set(key, spaced);
        return spaced;
      };

      return { textWidth };
    })();

    const getSamples = () => {
      const td = table.querySelector("tbody td") || table;
      const padLeft = parsePx(window.getComputedStyle(td).paddingLeft);
      const padRight = parsePx(window.getComputedStyle(td).paddingRight);
      const cellPad = padLeft + padRight;

      const primary = table.querySelector(".cell-primary") || td;
      const secondary = table.querySelector(".cell-secondary") || td;
      const muted = table.querySelector(".cell-muted") || td;
      const strong = table.querySelector(".cell-strong") || td;
      const th = table.querySelector("thead th") || td;

      return { cellPad, primary, secondary, muted, strong, th };
    };

    const autoFitColumns = (visibleRows) => {
      if (!colEls.length) return;
      const samples = getSamples();
      const pad = samples.cellPad + 18;

      const maxRows = Math.min(visibleRows.length, 600);
      const rowsSlice = visibleRows.slice(0, maxRows);
      const maxOf = (vals) => vals.reduce((m, v) => (v > m ? v : m), 0);

      let assetMax = measure.textWidth("资产", samples.th);
      let accountMax = measure.textWidth("账号", samples.th);
      let typeMax = measure.textWidth("类型 / 地域", samples.th);
      let expiredMax = measure.textWidth("到期时间", samples.th);

      rowsSlice.forEach((row) => {
        const name = row.getAttribute("data-name") || "-";
        const rid = row.getAttribute("data-resource-id") || "-";
        assetMax = Math.max(assetMax, maxOf([measure.textWidth(name, samples.primary), measure.textWidth(rid, samples.secondary)]));

        const acc = row.getAttribute("data-account-name") || "-";
        accountMax = Math.max(accountMax, measure.textWidth(acc, samples.muted));

        const t = row.getAttribute("data-resource-type") || "-";
        const region = row.getAttribute("data-region") || "-";
        typeMax = Math.max(typeMax, maxOf([measure.textWidth(t, samples.primary), measure.textWidth(region, samples.secondary)]));

        const exp = row.getAttribute("data-expired-at") || "-";
        const upd = `更新：${row.getAttribute("data-updated-at") || "-"}`;
        expiredMax = Math.max(expiredMax, maxOf([measure.textWidth(exp, samples.primary), measure.textWidth(upd, samples.secondary)]));
      });

      const assetW = Math.min(Math.max(assetMax + pad, 340), 1100);
      const accountW = Math.min(Math.max(accountMax + pad, 150), 540);
      const typeW = Math.min(Math.max(typeMax + pad, 160), 540);
      const expiredW = Math.min(Math.max(expiredMax + pad, 210), 540);

      const vendorW = 96;
      const remainingW = 112;
      const statusW = 176;
      const actionsW = 96;

      const setCol = (key, px) => {
        const col = colByKey.get(key);
        if (!col) return;
        col.style.width = `${Math.round(px)}px`;
      };

      setCol("asset", assetW);
      setCol("vendor", vendorW);
      setCol("account", accountW);
      setCol("type", typeW);
      setCol("expired", expiredW);
      setCol("remaining", remainingW);
      setCol("status", statusW);
      setCol("actions", actionsW);

      const total = assetW + vendorW + accountW + typeW + expiredW + remainingW + statusW + actionsW;
      if (tableWrap && tableWrap.clientWidth && total > tableWrap.clientWidth) {
        table.style.minWidth = `${Math.ceil(total)}px`;
      } else {
        table.style.minWidth = "0px";
      }
    };

    const balances = new Map();
    document.querySelectorAll("[data-balance-key][data-balance]").forEach((card) => {
      const key = card.getAttribute("data-balance-key") || "";
      const bal = card.getAttribute("data-balance") || "";
      const value = toNumber(bal);
      if (key) balances.set(key, { raw: bal, value });
    });

    document.querySelectorAll("span.badge[data-balance-key]").forEach((el) => {
      const key = el.getAttribute("data-balance-key") || "";
      const info = balances.get(key);
      if (!info) return setBadge(el, "soft", "—");
      if (info.value != null && info.value < 50) return setBadge(el, "danger", String(info.raw || info.value));
      return setBadge(el, "ok", String(info.raw || info.value));
    });

    // Asset rows: remaining days + risk
    let expiring7 = 0;
    const now = new Date();
    const expireThresholdDays = parseInt(document.body.getAttribute("data-expire-threshold"), 10) || 30;
    document.querySelectorAll("#assetsTable tbody tr[data-resource-id]").forEach((row) => {
      const vendor = row.getAttribute("data-vendor") || "";
      const accountId = row.getAttribute("data-account-id") || "0";
      const balanceKey = `${vendor}:${accountId}`;
      const expiredAtRaw = row.getAttribute("data-expired-at") || "";
      const expiredAt = parseISO(expiredAtRaw);
      const remainingBadge = row.querySelector("[data-remaining-days]");
      const riskBadge = row.querySelector("[data-risk-badge]");

      let remainingDays = null;
      if (expiredAt) {
        remainingDays = diffDays(expiredAt, now);
        if (remainingDays >= 0 && remainingDays <= expireThresholdDays) expiring7 += 1;
      }

      if (remainingDays == null) setBadge(remainingBadge, "soft", "—");
      else if (remainingDays < 0) setBadge(remainingBadge, "danger", `已过期 ${Math.abs(remainingDays)} 天`);
      else if (remainingDays <= 7) setBadge(remainingBadge, "danger", `${remainingDays} 天`);
      else if (remainingDays <= expireThresholdDays) setBadge(remainingBadge, "warn", `${remainingDays} 天`);
      else setBadge(remainingBadge, "ok", `${remainingDays} 天`);

      const balanceInfo = balances.get(balanceKey);
      const lowBalance = balanceInfo && balanceInfo.value != null && balanceInfo.value < 50;

      if (lowBalance) setBadge(riskBadge, "danger", "高危");
      else if (remainingDays != null && remainingDays < 0) setBadge(riskBadge, "danger", "已过期");
      else if (remainingDays != null && remainingDays <= expireThresholdDays) setBadge(riskBadge, "warn", "警告");
      else if (remainingDays != null) setBadge(riskBadge, "ok", "正常");
      else setBadge(riskBadge, "soft", "未知");
    });

    const expiringEl = document.querySelector("[data-stat='expiring7']");
    if (expiringEl) expiringEl.textContent = String(expiring7);

    let initialLowBalance = 0;
    balances.forEach((info) => {
      if (info.value != null && info.value < 50) initialLowBalance += 1;
    });
    const lowBalanceEl = document.querySelector("[data-stat='lowBalance']");
    if (lowBalanceEl) lowBalanceEl.textContent = String(initialLowBalance);

    // Search + filters (client-side)
    const search = document.getElementById("assetSearch");
    const countEl = document.getElementById("assetCount");
    const totalStatEl = document.querySelector("[data-stat='total']");
    const rows = Array.from(document.querySelectorAll("#assetsTable tbody tr[data-search]"));

    const vendorSel = document.getElementById("assetVendorFilter");
    const accountSel = document.getElementById("assetAccountFilter");
    const typeSel = document.getElementById("assetTypeFilter");
    const statusSel = document.getElementById("assetStatusFilter");
    const clearBtn = document.getElementById("assetClearFilters");

    const uniqueSorted = (items) => Array.from(new Set(items.filter(Boolean))).sort((a, b) => String(a).localeCompare(String(b)));

    const escapeAttr = (v) => String(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

    const buildOptions = (selectEl, values, keepFirst = true) => {
      if (!selectEl) return;
      const first = keepFirst ? (selectEl.querySelector("option") ? selectEl.querySelector("option").outerHTML : "") : "";
      const current = selectEl.value;
      const list = uniqueSorted(values);
      selectEl.innerHTML = first + list.map((v) => `<option value="${escapeAttr(v)}">${escapeAttr(v)}</option>`).join("");
      const has = Array.from(selectEl.options).some((o) => o.value === current);
      if (has) selectEl.value = current;
    };

    const getRowVendor = (row) => row.getAttribute("data-vendor") || "";
    const getRowAccount = (row) => row.getAttribute("data-account-id") || "";
    const getRowAccountName = (row) => row.getAttribute("data-account-name") || "";
    const getRowType = (row) => row.getAttribute("data-resource-type") || "";
    const getRowStatus = (row) => row.getAttribute("data-status") || "";

    const refreshFilterOptions = () => {
      const vendors = rows.map(getRowVendor);
      const selectedVendor = vendorSel ? String(vendorSel.value || "") : "";
      const scope = selectedVendor ? rows.filter((r) => getRowVendor(r) === selectedVendor) : rows;

      if (accountSel) {
        const accounts = scope.map((r) => ({ id: getRowAccount(r), name: getRowAccountName(r) }));
        const pairs = uniqueSorted(accounts.map((a) => `${a.id}::${a.name || a.id}`));
        const first = accountSel.querySelector("option") ? accountSel.querySelector("option").outerHTML : "<option value=''>全部账号</option>";
        const current = accountSel.value;
        accountSel.innerHTML =
          first +
          pairs
            .map((p) => {
              const idx = p.indexOf("::");
              const id = p.slice(0, idx);
              const name = p.slice(idx + 2) || id;
              return `<option value="${escapeAttr(id)}">${escapeAttr(name)}</option>`;
            })
            .join("");
        const has = Array.from(accountSel.options).some((o) => o.value === current);
        if (has) accountSel.value = current;
      }

      buildOptions(typeSel, scope.map(getRowType));
      buildOptions(statusSel, scope.map(getRowStatus));
      if (vendorSel && vendorSel.options.length <= 1) buildOptions(vendorSel, vendors);
    };

    const applyFilter = () => {
      const q = (search && search.value ? String(search.value) : "").trim().toLowerCase();
      const vendor = vendorSel ? String(vendorSel.value || "") : "";
      const account = accountSel ? String(accountSel.value || "") : "";
      const type = typeSel ? String(typeSel.value || "") : "";
      const status = statusSel ? String(statusSel.value || "") : "";

      let visible = 0;
      let expiring7Visible = 0;
      const visibleBalanceKeys = new Set();

      rows.forEach((row) => {
        const hay = row.getAttribute("data-search") || "";
        const rowVendor = getRowVendor(row);
        const rowAccount = getRowAccount(row);
        const rowType = getRowType(row);
        const rowStatus = getRowStatus(row);

        const ok =
          (!q || hay.includes(q)) &&
          (!vendor || rowVendor === vendor) &&
          (!account || rowAccount === account) &&
          (!type || rowType === type) &&
          (!status || rowStatus === status);

        row.style.display = ok ? "" : "none";
        if (!ok) return;
        visible += 1;

        const expiredAt = parseISO(row.getAttribute("data-expired-at") || "");
        if (expiredAt) {
          const remainingDays = diffDays(expiredAt, now);
          if (remainingDays >= 0 && remainingDays <= expireThresholdDays) expiring7Visible += 1;
        }

        const balanceKey = `${rowVendor}:${rowAccount || "0"}`;
        visibleBalanceKeys.add(balanceKey);
      });

      if (emptyFilterRow) {
        emptyFilterRow.hidden = !(rows.length > 0 && visible === 0);
      }

      if (countEl) countEl.textContent = String(visible);
      if (totalStatEl) totalStatEl.textContent = String(visible);
      if (expiringEl) expiringEl.textContent = String(expiring7Visible);

      let lowBalanceCount = 0;
      if (rows.length === 0) {
        balances.forEach((info) => {
          if (info.value != null && info.value < 50) lowBalanceCount += 1;
        });
      } else {
        visibleBalanceKeys.forEach((k) => {
          const info = balances.get(k);
          if (info && info.value != null && info.value < 50) lowBalanceCount += 1;
        });
      }
      if (lowBalanceEl) lowBalanceEl.textContent = String(lowBalanceCount);

      autoFitColumns(rows.filter((r) => r.style.display !== "none"));
    };

    refreshFilterOptions();
    applyFilter();

    const refit = debounce(() => autoFitColumns(rows.filter((r) => r.style.display !== "none")), 180);
    window.addEventListener("resize", refit);

    if (search) search.addEventListener("input", applyFilter);
    if (vendorSel) {
      vendorSel.addEventListener("change", () => {
        refreshFilterOptions();
        applyFilter();
      });
    }
    if (accountSel) accountSel.addEventListener("change", applyFilter);
    if (typeSel) typeSel.addEventListener("change", applyFilter);
    if (statusSel) statusSel.addEventListener("change", applyFilter);
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        if (search) search.value = "";
        if (vendorSel) vendorSel.value = "";
        if (accountSel) accountSel.value = "";
        if (typeSel) typeSel.value = "";
        if (statusSel) statusSel.value = "";
        refreshFilterOptions();
        applyFilter();
      });
    }

    // Detail modal with focus restore
    const modal = document.getElementById("assetDetailModal");
    const modalGrid = document.getElementById("assetDetailGrid");
    const modalSub = document.getElementById("assetDetailSub");
    const apiLink = document.getElementById("assetApiLink");
    const copyIdBtn = document.getElementById("assetCopyIdBtn");
    let lastFocusedBeforeModal = null;

    const openModal = (row, opener) => {
      if (!modal || !modalGrid) return;
      lastFocusedBeforeModal = opener || document.activeElement;

      const vendor = row.getAttribute("data-vendor") || "";
      const accountId = row.getAttribute("data-account-id") || "0";
      const accountName = row.getAttribute("data-account-name") || "";
      const resourceId = row.getAttribute("data-resource-id") || "";
      const name = row.getAttribute("data-name") || "";
      const region = row.getAttribute("data-region") || "";
      const resourceType = row.getAttribute("data-resource-type") || "";
      const status = row.getAttribute("data-status") || "";
      const expiredAt = row.getAttribute("data-expired-at") || "";
      const updatedAt = row.getAttribute("data-updated-at") || "";
      const bTag = row.getAttribute("data-business-tag") || "";
      const bDesc = row.getAttribute("data-business-desc") || "";
      const balanceInfo = balances.get(`${vendor}:${accountId}`);

      const vendorLabel =
        vendor === "aliyun" ? "阿里云" : vendor === "volcengine" ? "火山云" : vendor === "tencent" ? "腾讯云" : vendor || "-";
      if (modalSub) modalSub.textContent = `${vendorLabel} · ${accountName || "默认账号"} · ${name || resourceId || "—"}`;
      if (apiLink) {
        apiLink.href = `/api/assets/${encodeURIComponent(resourceId)}?vendor=${encodeURIComponent(vendor)}&account_id=${encodeURIComponent(
          accountId
        )}`;
      }
      const streamDetailLink = document.getElementById("assetStreamDetailLink");
      if (streamDetailLink) {
        if (vendor === "tencent") {
          streamDetailLink.hidden = false;
          streamDetailLink.href = `/streams?open=${encodeURIComponent(resourceId)}`;
        } else {
          streamDetailLink.hidden = true;
        }
      }
      if (copyIdBtn) copyIdBtn.setAttribute("data-copy", resourceId);

      const items = [
        ["资源 ID", resourceId],
        ["实例名称", name || "-"],
        ["厂商", vendorLabel],
        ["账号", accountName || "默认账号"],
      ];
      if (bTag || bDesc) {
        items.push(["人工业务标识", [bTag, bDesc].filter(Boolean).join(" · ")]);
      }
      items.push(
        ["配置与地域", `${resourceType || "-"} · ${region || "-"}`],
        ["到期时间", expiredAt || "-"],
        ["账号余额", balanceInfo ? `${balanceInfo.raw || "-"} CNY` : "-"],
        ["实例状态", status || "-"],
        ["更新时间", updatedAt || "-"]
      );

      modalGrid.innerHTML = items
        .map(
          ([k, v]) =>
            `<div class="detail-item"><div class="detail-k">${k}</div><div class="detail-v">${String(v)
              .replace(/&/g, "&amp;")
              .replace(/</g, "&lt;")
              .replace(/>/g, "&gt;")}</div></div>`
        )
        .join("");

      const queryPriceBtn = document.getElementById("assetQueryPriceBtn");
      const pricePeriodSel = document.getElementById("assetPricePeriodSelect");
      const priceResult = document.getElementById("assetPriceResult");
      if (priceResult) priceResult.textContent = "";

      const supportsPricing = vendor === "aliyun" || vendor === "tencent";
      if (pricePeriodSel) {
        pricePeriodSel.hidden = !supportsPricing;
      }

      if (queryPriceBtn) {
        if (supportsPricing) {
          queryPriceBtn.hidden = false;
          queryPriceBtn.onclick = async () => {
            const periodInfo = parsePeriodValue(pricePeriodSel ? pricePeriodSel.value : "1:Month");
            queryPriceBtn.textContent = "查询中...";
            queryPriceBtn.disabled = true;
            if (priceResult) priceResult.textContent = "";
            try {
              const priceInfo = await fetchRenewalPrice({
                vendor,
                resourceId,
                resourceType,
                region,
                accountId,
                period: periodInfo.period,
                periodUnit: periodInfo.periodUnit,
              });
              if (priceResult) {
                const origText = priceInfo.originalPrice != null ? `￥${priceInfo.originalPrice}` : "--";
                const tradeText = priceInfo.tradePrice != null ? `￥${priceInfo.tradePrice}` : "--";
                priceResult.textContent = `${priceInfo.periodLabel || periodInfo.label} 原价 / 折后价：${origText} / ${tradeText}`;
              }
            } catch (err) {
              if (priceResult) priceResult.textContent = `询价异常：${err.message}`;
            } finally {
              queryPriceBtn.textContent = "查询续费价格";
              queryPriceBtn.disabled = false;
            }
          };
        } else {
          queryPriceBtn.hidden = true;
        }
      }

      modal.hidden = false;
      const closeBtn = modal.querySelector("button[data-modal-close]");
      if (closeBtn) closeBtn.focus();
    };

    const parsePeriodValue = (raw) => {
      const text = String(raw || "1:Month");
      const parts = text.split(":");
      const period = Math.max(1, parseInt(parts[0], 10) || 1);
      const periodUnit = (parts[1] || "Month").trim() === "Year" ? "Year" : "Month";
      let label = `${period} 个月`;
      if (periodUnit === "Year") {
        label = period === 1 ? "年付（1 年）" : `${period} 年付（${period} 年）`;
      } else if (period === 1) {
        label = "月付（1 个月）";
      } else if (period === 3) {
        label = "季付（3 个月）";
      } else if (period === 6) {
        label = "半年付（6 个月）";
      }
      return { period, periodUnit, label };
    };

    const fetchRenewalPrice = async ({ vendor, resourceId, resourceType, region, accountId, period, periodUnit }) => {
      const endpoint =
        vendor === "aliyun"
          ? "/api/cloud/aliyun/price"
          : vendor === "tencent"
            ? "/api/cloud/tencent/price"
            : null;
      if (!endpoint) {
        throw new Error("当前厂商暂不支持实时续费询价");
      }
      const url =
        `${endpoint}?resource_id=${encodeURIComponent(resourceId)}` +
        `&resource_type=${encodeURIComponent(resourceType)}` +
        `&region=${encodeURIComponent(region)}` +
        `&account_id=${encodeURIComponent(accountId)}` +
        `&period=${encodeURIComponent(String(period))}` +
        `&period_unit=${encodeURIComponent(periodUnit)}`;
      const res = await fetch(url);
      const payload = await res.json();
      if (!payload.ok) {
        throw new Error(payload.error || JSON.stringify(payload));
      }

      let orig = null;
      let trade = null;
      let periodLabel = "";
      if (payload.price && typeof payload.price === "object") {
        orig = payload.price.original_price;
        trade = payload.price.trade_price;
        periodLabel = payload.price.period_label || "";
      } else if (payload.data && payload.data.PriceInfo) {
        const info = payload.data.PriceInfo;
        const priceObj = info.Price || info;
        orig = priceObj.OriginalPrice;
        trade = priceObj.TradePrice;
      }

      if (orig === undefined && trade === undefined) {
        throw new Error("返回结果无价格数据（可能为按量计费或不支持该资源类型）");
      }
      if (orig === null && trade === null) {
        throw new Error("返回结果无价格数据（可能为按量计费或不支持该资源类型）");
      }
      return { originalPrice: orig, tradePrice: trade, periodLabel };
    };

    const closeModal = () => {
      if (!modal || modal.hidden) return;
      modal.hidden = true;
      if (lastFocusedBeforeModal && typeof lastFocusedBeforeModal.focus === "function") {
        lastFocusedBeforeModal.focus();
      }
      lastFocusedBeforeModal = null;
    };

    document.addEventListener("click", (event) => {
      const close = closest(event.target, "[data-modal-close]");
      if (close) return closeModal();

      const btn = closest(event.target, "[data-asset-detail]");
      if (!btn) return;
      const row = btn.closest("tr");
      if (row) openModal(row, btn);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closeModal();
    });

    // Export functionality (Markdown & Excel with concurrent Aliyun + Tencent multi-period pricing)
    const exportMarkdownBtn = document.getElementById("exportMarkdownBtn");
    const exportExcelBtn = document.getElementById("exportExcelBtn");
    const exportPeriodSelect = document.getElementById("exportPeriodSelect");

    const getExportData = () => {
      const grouped = {};
      const visibleRows = Array.from(document.querySelectorAll("#assetsTable tbody tr[data-search]")).filter(
        (r) => r.style.display !== "none"
      );

      visibleRows.forEach((row) => {
        const account = row.getAttribute("data-account-name") || "默认账号";
        if (!grouped[account]) grouped[account] = [];
        const vRaw = row.getAttribute("data-vendor") || "";
        grouped[account].push({
          name: row.getAttribute("data-name") || "-",
          resourceId: row.getAttribute("data-resource-id") || "-",
          vendorRaw: vRaw,
          vendor: vRaw === "aliyun" ? "阿里云" : vRaw === "volcengine" ? "火山云" : vRaw === "tencent" ? "腾讯云" : vRaw,
          accountId: row.getAttribute("data-account-id") || "0",
          type: row.getAttribute("data-resource-type") || "-",
          region: row.getAttribute("data-region") || "-",
          status: row.getAttribute("data-status") || "-",
          expiredAt: row.getAttribute("data-expired-at") || "-",
        });
      });
      return grouped;
    };

    const enrichWithPricing = async (grouped, periodInfo) => {
      const fetchPromises = [];
      for (const account in grouped) {
        for (const item of grouped[account]) {
          item.priceStr = "—";
          item.priceValue = 0;
          if (item.vendorRaw === "aliyun" || item.vendorRaw === "tencent") {
            const p = fetchRenewalPrice({
              vendor: item.vendorRaw,
              resourceId: item.resourceId,
              resourceType: item.type,
              region: item.region,
              accountId: item.accountId,
              period: periodInfo.period,
              periodUnit: periodInfo.periodUnit,
            })
              .then((priceInfo) => {
                const trade = priceInfo.tradePrice != null ? priceInfo.tradePrice : priceInfo.originalPrice;
                if (trade !== undefined && trade !== null) {
                  item.priceStr = `￥${trade}`;
                  item.priceValue = parseFloat(trade) || 0;
                }
              })
              .catch(() => {});
            fetchPromises.push(p);
          }
        }
      }
      if (fetchPromises.length > 0) {
        await Promise.all(fetchPromises);
      }
    };

    const downloadFile = (content, filename, type) => {
      const blob = new Blob([content], { type });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    };

    if (exportMarkdownBtn) {
      exportMarkdownBtn.addEventListener("click", async () => {
        const originalText = exportMarkdownBtn.textContent;
        const periodInfo = parsePeriodValue(exportPeriodSelect ? exportPeriodSelect.value : "1:Month");
        exportMarkdownBtn.textContent = "正在计算价格并生成...";
        exportMarkdownBtn.disabled = true;

        try {
          const grouped = getExportData();
          await enrichWithPricing(grouped, periodInfo);

          let totalCost = 0;
          let body = "";
          for (const account in grouped) {
            body += `## 账号：${account}\n\n`;
            body += `| 实例名称 | 资源 ID | 厂商 | 类型 | 地域 | 状态 | 到期时间 | 预估续费价格（${periodInfo.label}） |\n`;
            body += "|---|---|---|---|---|---|---|---|\n";
            let accountTotal = 0;
            grouped[account].forEach((item) => {
              accountTotal += item.priceValue;
              totalCost += item.priceValue;
              body += `| ${item.name} | ${item.resourceId} | ${item.vendor} | ${item.type} | ${item.region} | ${item.status} | ${item.expiredAt} | ${item.priceStr} |\n`;
            });
            body += `| **小计** | | | | | | | **￥${accountTotal.toFixed(2)}** |\n\n`;
          }

          const md = `# 资产导出汇总 · ${periodInfo.label}（总计金额：￥${totalCost.toFixed(2)}）\n\n${body}\n### 【整表总计预估费用（${periodInfo.label}）】：￥${totalCost.toFixed(2)}\n`;
          downloadFile(md, "assets_export.md", "text/markdown;charset=utf-8;");
        } catch (err) {
          window.alert("导出失败：" + err.message);
        } finally {
          exportMarkdownBtn.textContent = originalText;
          exportMarkdownBtn.disabled = false;
        }
      });
    }

    if (exportExcelBtn) {
      exportExcelBtn.addEventListener("click", async () => {
        const originalText = exportExcelBtn.textContent;
        const periodInfo = parsePeriodValue(exportPeriodSelect ? exportPeriodSelect.value : "1:Month");
        exportExcelBtn.textContent = "正在计算价格并生成...";
        exportExcelBtn.disabled = true;

        try {
          const grouped = getExportData();
          await enrichWithPricing(grouped, periodInfo);

          let totalCost = 0;
          let sectionsHtml = "";
          for (const account in grouped) {
            sectionsHtml += `<h2>账号：${account}</h2>`;
            sectionsHtml +=
              `<table border="1"><tr><th>实例名称</th><th>资源 ID</th><th>厂商</th><th>类型</th><th>地域</th><th>状态</th><th>到期时间</th><th>预估续费价格（${periodInfo.label}）</th></tr>`;
            let accountTotal = 0;
            grouped[account].forEach((item) => {
              accountTotal += item.priceValue;
              totalCost += item.priceValue;
              sectionsHtml += `<tr><td>${item.name}</td><td style="mso-number-format:'\\@'">${item.resourceId}</td><td>${item.vendor}</td><td>${item.type}</td><td>${item.region}</td><td>${item.status}</td><td>${item.expiredAt}</td><td>${item.priceStr}</td></tr>`;
            });
            sectionsHtml += `<tr><td colspan="7" align="right"><b>小计</b></td><td><b>￥${accountTotal.toFixed(2)}</b></td></tr>`;
            sectionsHtml += "</table><br>";
          }

          const html =
            '<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:x="urn:schemas-microsoft-com:office:excel" xmlns="http://www.w3.org/TR/REC-html40">' +
            '<head><meta charset="utf-8"><!--[if gte mso 9]><xml><x:ExcelWorkbook><x:ExcelWorksheets><x:ExcelWorksheet><x:Name>Assets</x:Name><x:WorksheetOptions><x:DisplayGridlines/></x:WorksheetOptions></x:ExcelWorksheet></x:ExcelWorksheets></x:ExcelWorkbook></xml><![endif]--></head><body>' +
            `<h1>资产财务概览 · ${periodInfo.label}（总计金额：￥${totalCost.toFixed(2)}）</h1>` +
            sectionsHtml +
            `<h2>【整表总计预估费用（${periodInfo.label}）】：￥${totalCost.toFixed(2)}</h2>` +
            "</body></html>";

          downloadFile(html, "assets_export.xls", "application/vnd.ms-excel");
        } catch (err) {
          window.alert("导出失败：" + err.message);
        } finally {
          exportExcelBtn.textContent = originalText;
          exportExcelBtn.disabled = false;
        }
      });
    }
  })();

  // Streams ledger page: single-instance 4-stream telemetry & SVG chart modal
  (function () {
    const modal = document.getElementById("instanceStreamModal");
    if (!modal) return;

    const titleEl = document.getElementById("streamModalTitle");
    const subEl = document.getElementById("streamModalSub");
    const metaGrid = document.getElementById("streamInstanceMetaGrid");
    const periodSel = document.getElementById("streamChartPeriod");
    const metricSel = document.getElementById("streamChartMetric");
    const chartStats = document.getElementById("streamChartStats");
    const svgWrap = document.getElementById("streamChartSvgWrap");
    const billingSummary = document.getElementById("streamBillingSummary");
    const billingTbody = document.getElementById("streamBillingTbody");
    const eventsTbody = document.getElementById("streamEventsTbody");
    const usageSection = document.getElementById("streamUsageSection");
    const usageTbody = document.getElementById("streamUsageTbody");
    const rawApiLink = document.getElementById("streamRawApiLink");

    let activePayload = null;
    let lastOpener = null;

    const esc = (s) =>
      String(s == null ? "" : s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");

    const metricUnits = {
      CpuUsage: "%",
      MemUsage: "%",
      CpuLoadavg: "",
      WanOutBandwidth: " Mbps",
      WanInBandwidth: " Mbps",
      DiskUsage: "%",
      TcpCurrEstab: " 个",
      DiskReadTraffic: " KB/s",
      DiskWriteTraffic: " KB/s",
    };

    const fmtShortTime = (isoStr, period) => {
      const d = parseISO(isoStr);
      if (!d) return String(isoStr || "").slice(0, 16);
      const pad2 = (n) => String(n).padStart(2, "0");
      if (String(period) === "86400") {
        return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
      }
      return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
    };

    const renderSvgCurve = () => {
      if (!svgWrap || !chartStats) return;
      if (!activePayload || !activePayload.found) {
        chartStats.textContent = "暂无数据";
        svgWrap.innerHTML = `<div class="organic-empty-note">未找到该实例的台账档案。</div>`;
        return;
      }
      const period = periodSel ? String(periodSel.value || "300") : "300";
      const metric = metricSel ? String(metricSel.value || "CpuUsage") : "CpuUsage";
      const unit = metricUnits[metric] || "";
      const seriesMap = period === "86400" ? activePayload.series_86400 || {} : activePayload.series_300 || {};
      const pts = Array.isArray(seriesMap[metric]) ? seriesMap[metric].filter((p) => p && p.v != null) : [];
      const inst = activePayload.instance || {};

      if (!pts.length) {
        chartStats.textContent = `当前指标 ${metric} (Period=${period}s) 暂无采样点`;
        const retiredHint =
          inst.lifecycle_status === "已退租"
            ? "该实例属于历史已退租/已销毁服务器。按腾讯云云监控限制（instance has been destroyed）及 A7.4 规范，已销毁实例无法补拉监控曲线，其生命周期记录完整保留于下方费用流水中。"
            : period === "86400"
              ? "尚未拉取 186 天日粒度指标（目前日粒度默认回填 CpuUsage 与 WanOutBandwidth；可执行 2026H2 回填获取）。"
              : "尚未采集到该指标的 5 分钟采样点，可点击页面上方“立即拉取 5 分钟性能指标 (M2)”获取最新数据。";
        svgWrap.innerHTML = `<div class="organic-empty-note">${esc(retiredHint)}</div>`;
        return;
      }

      const vals = pts.map((p) => Number(p.v) || 0);
      const minV = Math.min(...vals);
      const maxV = Math.max(...vals);
      const avgV = vals.reduce((a, b) => a + b, 0) / vals.length;
      const lastV = vals[vals.length - 1];
      chartStats.textContent =
        `共 ${pts.length} 个采样点 · 最新 ${lastV.toFixed(2)}${unit} · 均值 ${avgV.toFixed(2)}${unit} · ` +
        `峰值 ${maxV.toFixed(2)}${unit} · 最低 ${minV.toFixed(2)}${unit}`;

      const W = 760;
      const H = 200;
      const padL = 52;
      const padR = 20;
      const padT = 18;
      const padB = 34;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;
      const yLow = minV >= 0 && maxV <= 100 && unit === "%" ? 0 : Math.min(0, minV);
      const yHigh = maxV > yLow ? maxV * 1.08 : yLow + 1;

      const xOf = (idx) => (pts.length === 1 ? padL + plotW / 2 : padL + (idx / (pts.length - 1)) * plotW);
      const yOf = (val) => padT + plotH - ((val - yLow) / (yHigh - yLow)) * plotH;

      const coords = pts.map((p, i) => [xOf(i), yOf(Number(p.v) || 0)]);
      const linePath = coords.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
      const baseLineY = (padT + plotH).toFixed(1);
      const areaPath =
        coords.length > 1
          ? `${linePath} L${coords[coords.length - 1][0].toFixed(1)},${baseLineY} L${coords[0][0].toFixed(1)},${baseLineY} Z`
          : "";

      const firstLabel = esc(fmtShortTime(pts[0].ts, period));
      const midLabel = pts.length > 2 ? esc(fmtShortTime(pts[Math.floor(pts.length / 2)].ts, period)) : "";
      const lastLabel = pts.length > 1 ? esc(fmtShortTime(pts[pts.length - 1].ts, period)) : "";

      const yMid = (yLow + yHigh) / 2;
      svgWrap.innerHTML = `
        <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(metric)} 性能趋势曲线">
          <defs>
            <linearGradient id="organicSageGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#8b9d77" stop-opacity="0.34" />
              <stop offset="100%" stop-color="#8b9d77" stop-opacity="0.03" />
            </linearGradient>
          </defs>
          <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="rgba(92,64,51,0.12)" stroke-dasharray="4 4" />
          <line x1="${padL}" y1="${(padT + plotH / 2).toFixed(1)}" x2="${W - padR}" y2="${(padT + plotH / 2).toFixed(1)}" stroke="rgba(92,64,51,0.12)" stroke-dasharray="4 4" />
          <line x1="${padL}" y1="${baseLineY}" x2="${W - padR}" y2="${baseLineY}" stroke="rgba(92,64,51,0.22)" />
          <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="rgba(92,64,51,0.7)" font-size="11">${yHigh.toFixed(1)}</text>
          <text x="${padL - 8}" y="${(padT + plotH / 2 + 4).toFixed(1)}" text-anchor="end" fill="rgba(92,64,51,0.7)" font-size="11">${yMid.toFixed(1)}</text>
          <text x="${padL - 8}" y="${Number(baseLineY) + 4}" text-anchor="end" fill="rgba(92,64,51,0.7)" font-size="11">${yLow.toFixed(1)}</text>
          ${areaPath ? `<path d="${areaPath}" fill="url(#organicSageGrad)" />` : ""}
          <path d="${linePath}" fill="none" stroke="#6b7d58" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
          <circle cx="${coords[coords.length - 1][0].toFixed(1)}" cy="${coords[coords.length - 1][1].toFixed(1)}" r="4" fill="#d4a373" stroke="#5c4033" stroke-width="1.4" />
          <text x="${padL}" y="${H - 10}" text-anchor="start" fill="rgba(92,64,51,0.72)" font-size="11">${firstLabel}</text>
          ${midLabel ? `<text x="${(padL + plotW / 2).toFixed(1)}" y="${H - 10}" text-anchor="middle" fill="rgba(92,64,51,0.72)" font-size="11">${midLabel}</text>` : ""}
          ${lastLabel ? `<text x="${W - padR}" y="${H - 10}" text-anchor="end" fill="rgba(92,64,51,0.72)" font-size="11">${lastLabel}</text>` : ""}
        </svg>
      `;
    };

    const openStreamModal = async (instanceId, opener) => {
      if (!instanceId) return;
      lastOpener = opener || document.activeElement;
      modal.hidden = false;
      const closeBtn = modal.querySelector("button[data-stream-modal-close]");
      if (closeBtn) closeBtn.focus();

      if (titleEl) titleEl.textContent = `实例四流档案 · ${instanceId}`;
      if (subEl) subEl.textContent = "正在读取台账、性能曲线、费用流水与生命周期事件...";
      if (rawApiLink) rawApiLink.href = `/api/ledger/instances/${encodeURIComponent(instanceId)}`;
      if (svgWrap) svgWrap.innerHTML = `<div class="organic-empty-note">加载中...</div>`;

      try {
        const res = await fetch(`/api/ledger/instances/${encodeURIComponent(instanceId)}`);
        if (!res.ok) {
          const errText = await res.text();
          throw new Error(`HTTP ${res.status}: ${(errText || "").slice(0, 160)}`);
        }
        const data = await res.json();
        activePayload = data;
        if (!data || !data.found) {
          if (subEl) subEl.textContent = "台账中未检索到该实例（请先同步或初始化台账）";
          renderSvgCurve();
          return;
        }
        const inst = data.instance || {};
        if (subEl) {
          subEl.textContent =
            `${(inst.product_type || "tencent").toUpperCase()} · ${inst.business_tag || inst.name || instanceId} · ` +
            `${inst.lifecycle_status || "在用"} (${inst.status || "-"})`;
        }
        if (metaGrid) {
          const metaItems = [
            ["实例 ID", inst.instance_id || instanceId],
            ["人工业务标识", [inst.business_tag, inst.business_desc].filter(Boolean).join(" · ") || "-"],
            ["产品类型 / 地域", `${(inst.product_type || "-").toUpperCase()} · ${inst.region || "-"}`],
            ["公网 / 内网 IP", `${inst.public_ip || "-"} / ${inst.private_ip || "-"}`],
            ["规格 / 操作系统", `${inst.cpu || "-"}C ${inst.mem || "-"}G · ${inst.os || "-"}`],
            ["生命周期 / 计费", `${inst.lifecycle_status || "-"} · ${inst.billing_mode || "-"}`],
            ["创建时间 / 首笔月", inst.created_time || inst.acquired_month || "-"],
            ["到期 / 退租时间", inst.released_at ? `已退租: ${inst.released_at}` : inst.expired_time || "-"],
          ];
          metaGrid.innerHTML = metaItems
            .map(([k, v]) => `<div class="detail-item"><div class="detail-k">${esc(k)}</div><div class="detail-v">${esc(v)}</div></div>`)
            .join("");
        }

        // 若该实例无 5 分钟采样但有 186 天日粒度采样，自动切到 86400 视图
        const has300 = data.series_300 && Object.keys(data.series_300).length > 0;
        const has86400 = data.series_86400 && Object.keys(data.series_86400).length > 0;
        if (periodSel) {
          periodSel.value = !has300 && has86400 ? "86400" : "300";
        }
        renderSvgCurve();

        // 业务调用量
        const usageRows = Array.isArray(data.business_usage) ? data.business_usage : [];
        if (usageSection && usageTbody) {
          if (usageRows.length > 0) {
            usageSection.hidden = false;
            usageTbody.innerHTML = usageRows
              .slice(0, 30)
              .map(
                (u) =>
                  `<tr><td class="cell-mono">${esc(u.date)}</td><td class="cell-strong">${esc(u.call_count)}</td><td class="cell-mono">${esc(u.total_tokens)}</td></tr>`
              )
              .join("");
          } else {
            usageSection.hidden = true;
            usageTbody.innerHTML = "";
          }
        }

        // 费用流水
        const bills = Array.isArray(data.billing) ? data.billing : [];
        if (billingSummary) {
          const sumSummary = bills
            .filter((b) => b.source_api === "resource_summary")
            .reduce((acc, b) => acc + (Number(b.cost) || 0), 0);
          const sumDetail = bills
            .filter((b) => b.source_api === "detail")
            .reduce((acc, b) => acc + (Number(b.cost) || 0), 0);
          billingSummary.textContent = `共检索到 ${bills.length} 条账单记录 · 月资源汇总累计 ${sumSummary.toFixed(4)} CNY · L3 明细累计 ${sumDetail.toFixed(4)} CNY`;
        }
        if (billingTbody) {
          billingTbody.innerHTML = bills.length
            ? bills
                .map(
                  (b) =>
                    `<tr><td class="cell-mono">${esc(b.pay_time || b.billing_month)}</td><td><span class="badge badge-soft">${esc(b.source_api)}</span></td><td>${esc(b.action_type || "-")}</td><td class="cell-muted">${esc(b.product_name || "-")}</td><td class="cell-strong cell-mono">${Number(b.cost || 0).toFixed(4)}</td></tr>`
                )
                .join("")
            : `<tr><td colspan="5" class="cell-empty">暂无该实例关联的费用流水记录。</td></tr>`;
        }

        // 生命周期事件
        const evs = Array.isArray(data.events) ? data.events : [];
        if (eventsTbody) {
          eventsTbody.innerHTML = evs.length
            ? evs
                .map(
                  (e) =>
                    `<tr><td class="cell-mono">${esc(e.occur_time)}</td><td class="cell-strong">${esc(e.event_type)}</td><td><span class="badge ${Number(e.event_status) === 1 ? "badge-danger" : "badge-ok"}">${Number(e.event_status) === 1 ? "异常" : "正常/恢复"}</span></td><td class="cell-muted">${esc(e.source)}</td></tr>`
                )
                .join("")
            : `<tr><td colspan="4" class="cell-empty">暂无该实例的生命周期事件。</td></tr>`;
        }
      } catch (err) {
        if (subEl) subEl.textContent = `读取详情失败：${err.message}`;
      }
    };

    const closeStreamModal = () => {
      if (modal.hidden) return;
      modal.hidden = true;
      if (lastOpener && typeof lastOpener.focus === "function") {
        lastOpener.focus();
      }
      lastOpener = null;
    };

    if (periodSel) periodSel.addEventListener("change", renderSvgCurve);
    if (metricSel) metricSel.addEventListener("change", renderSvgCurve);

    document.addEventListener("click", (event) => {
      const closeEl = closest(event.target, "[data-stream-modal-close]");
      if (closeEl) {
        closeStreamModal();
        return;
      }
      const openBtn = closest(event.target, "[data-open-stream-detail]");
      if (openBtn) {
        openStreamModal(openBtn.getAttribute("data-open-stream-detail") || "", openBtn);
      }
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !modal.hidden) closeStreamModal();
    });

    // 支持从 /assets?open=lhins-xxx 跳转自动展开该实例四流详情
    const urlParams = new URLSearchParams(window.location.search || "");
    const autoOpenId = (urlParams.get("open") || "").trim();
    if (autoOpenId) {
      openStreamModal(autoOpenId, null);
    }
  })();

  // Server Logs Overview page: daily log activity SVG charts & desensitized sample viewer modal
  (function () {
    const escHtml = (s) =>
      String(s == null ? "" : s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");

    const renderDailyLogBarSvg = (container, rows, labelTitle) => {
      if (!container) return;
      const pts = Array.isArray(rows)
        ? rows.filter((r) => r && r.date && Number(r.total_lines) > 0)
        : [];
      if (!pts.length) {
        return;
      }

      const vals = pts.map((p) => Number(p.total_lines) || 0);
      const maxV = Math.max(...vals, 1);
      const W = 820;
      const H = 200;
      const padL = 62;
      const padR = 20;
      const padT = 18;
      const padB = 34;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;
      const barGap = pts.length > 90 ? 1 : 2;
      const slotW = plotW / pts.length;
      const barW = Math.max(2, Math.min(18, slotW - barGap));
      const baseY = padT + plotH;

      const barsSvg = pts
        .map((p, idx) => {
          const v = Number(p.total_lines) || 0;
          const h = Math.max(2, (v / (maxV * 1.06)) * plotH);
          const x = padL + idx * slotW + (slotW - barW) / 2;
          const y = baseY - h;
          return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="2" fill="#8b9d77" fill-opacity="0.82"><title>${escHtml(p.date)}: ${v.toLocaleString()} 行</title></rect>`;
        })
        .join("");

      const fmtNum = (n) => (n >= 1000000 ? `${(n / 1000000).toFixed(1)}M` : n >= 1000 ? `${(n / 1000).toFixed(0)}k` : String(Math.round(n)));
      const firstD = escHtml(pts[0].date);
      const midD = pts.length > 2 ? escHtml(pts[Math.floor(pts.length / 2)].date) : "";
      const lastD = pts.length > 1 ? escHtml(pts[pts.length - 1].date) : "";

      container.innerHTML = `
        <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${escHtml(labelTitle || "每日运行日志量分布")}">
          <line x1="${padL}" y1="${padT}" x2="${W - padR}" y2="${padT}" stroke="rgba(92,64,51,0.12)" stroke-dasharray="4 4" />
          <line x1="${padL}" y1="${(padT + plotH / 2).toFixed(1)}" x2="${W - padR}" y2="${(padT + plotH / 2).toFixed(1)}" stroke="rgba(92,64,51,0.12)" stroke-dasharray="4 4" />
          <line x1="${padL}" y1="${baseY}" x2="${W - padR}" y2="${baseY}" stroke="rgba(92,64,51,0.22)" />
          <text x="${padL - 8}" y="${padT + 4}" text-anchor="end" fill="rgba(92,64,51,0.72)" font-size="11">${fmtNum(maxV * 1.06)}</text>
          <text x="${padL - 8}" y="${(padT + plotH / 2 + 4).toFixed(1)}" text-anchor="end" fill="rgba(92,64,51,0.72)" font-size="11">${fmtNum((maxV * 1.06) / 2)}</text>
          <text x="${padL - 8}" y="${baseY + 4}" text-anchor="end" fill="rgba(92,64,51,0.72)" font-size="11">0</text>
          ${barsSvg}
          <text x="${padL}" y="${H - 10}" text-anchor="start" fill="rgba(92,64,51,0.75)" font-size="11">${firstD}</text>
          ${midD ? `<text x="${(padL + plotW / 2).toFixed(1)}" y="${H - 10}" text-anchor="middle" fill="rgba(92,64,51,0.75)" font-size="11">${midD}</text>` : ""}
          ${lastD ? `<text x="${W - padR}" y="${H - 10}" text-anchor="end" fill="rgba(92,64,51,0.75)" font-size="11">${lastD}</text>` : ""}
        </svg>
      `;
    };

    const clusterChartWrap = document.getElementById("clusterDailyLogSvgWrap");
    if (clusterChartWrap) {
      const rawJson = clusterChartWrap.getAttribute("data-daily-series");
      if (rawJson) {
        try {
          const parsed = JSON.parse(rawJson);
          if (Array.isArray(parsed) && parsed.length > 0) {
            renderDailyLogBarSvg(clusterChartWrap, parsed, "全集群每日运行日志趋势");
          }
        } catch (_) {}
      }
    }

    const modal = document.getElementById("serverLogsModal");
    if (!modal) return;

    const titleEl = document.getElementById("logsModalTitle");
    const subEl = document.getElementById("logsModalSub");
    const chartStats = document.getElementById("logsModalChartStats");
    const svgWrap = document.getElementById("logsModalSvgWrap");
    const tabsWrap = document.getElementById("logsModalCategoryTabs");
    const metaEl = document.getElementById("logsModalArchiveMeta");
    const viewerEl = document.getElementById("logsModalSampleViewer");

    let currentArchives = [];
    let lastOpener = null;

    const selectArchiveTab = (idx) => {
      if (!currentArchives.length) {
        if (metaEl) metaEl.textContent = "暂无已归档日志分类";
        if (viewerEl) {
          viewerEl.textContent =
            "尚未拉取该服务器的脱敏日志切片。请点击页面右上角「一键拉取 7 台服务器脱敏日志归档」或运行 collect_7servers_logs.bat。";
        }
        return;
      }
      const safeIdx = Math.max(0, Math.min(idx, currentArchives.length - 1));
      const arch = currentArchives[safeIdx];
      qsa(".log-tab-btn", tabsWrap).forEach((btn, i) => {
        btn.classList.toggle("active", i === safeIdx);
      });
      if (metaEl) {
        const shaTxt = arch.sha256 ? ` · SHA256: ${String(arch.sha256).slice(0, 16)}...` : "";
        metaEl.textContent =
          `类别: ${arch.category_label || arch.category} · 覆盖区间: ${arch.earliest_date || "-"} ~ ${arch.latest_date || "-"} · ` +
          `源总行数: ${Number(arch.total_lines || 0).toLocaleString()} 行 · 包含源: ${arch.source_summary || "-"}${shaTxt}`;
      }
      if (viewerEl) {
        viewerEl.textContent =
          arch.sample_text ||
          "当前仅导入了摸底存量基线（尚未拉取脱敏原始日志切片）。\n点击页面右上角「一键拉取 7 台服务器脱敏日志归档」即可就地脱敏提取真实日志原文切片。";
      }
    };

    const openLogsModal = async (instanceId, opener) => {
      if (!instanceId) return;
      lastOpener = opener || document.activeElement;
      modal.hidden = false;
      const closeBtn = modal.querySelector("button[data-logs-modal-close]");
      if (closeBtn) closeBtn.focus();

      if (titleEl) titleEl.textContent = `服务器日志留存档案 · ${instanceId}`;
      if (subEl) subEl.textContent = "正在加载按日日志统计与脱敏样本切片...";
      if (svgWrap) svgWrap.innerHTML = `<div class="organic-empty-note">加载中...</div>`;
      if (tabsWrap) tabsWrap.innerHTML = "";
      if (viewerEl) viewerEl.textContent = "正在读取本地归档切片...";

      try {
        const res = await fetch(`/api/ledger/logs/instances/${encodeURIComponent(instanceId)}`);
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const data = await res.json();
        if (!data || !data.found) {
          if (subEl) subEl.textContent = "未检索到该实例的台账记录";
          return;
        }
        const inst = data.instance || {};
        if (subEl) {
          subEl.textContent =
            `${(inst.product_type || "").toUpperCase()} · ${inst.business_tag || inst.name || instanceId} · ` +
            `公网 IP ${inst.public_ip || "-"} · 上线时间 ${(inst.created_time || "").slice(0, 10) || "-"}`;
        }

        const timeline = Array.isArray(data.daily_timeline) ? data.daily_timeline : [];
        if (timeline.length > 0) {
          const sumLines = timeline.reduce((a, b) => a + (Number(b.total_lines) || 0), 0);
          if (chartStats) {
            chartStats.textContent =
              `活跃天数 ${timeline.length} 天 (${timeline[0].date} ~ ${timeline[timeline.length - 1].date}) · ` +
              `2026H2 窗口累计 ${sumLines.toLocaleString()} 行`;
          }
          renderDailyLogBarSvg(svgWrap, timeline, `${instanceId} 每日日志量`);
        } else {
          if (chartStats) chartStats.textContent = "尚未生成按日细分序列";
          if (svgWrap) {
            svgWrap.innerHTML = `<div class="organic-empty-note">执行一次「一键拉取 7 台服务器脱敏日志归档」后，此处将展示精确到每一天的日志产出柱状趋势图。</div>`;
          }
        }

        currentArchives = Array.isArray(data.archives) ? data.archives : [];
        if (tabsWrap) {
          tabsWrap.innerHTML = currentArchives
            .map(
              (a, i) =>
                `<button type="button" class="log-tab-btn${i === 0 ? " active" : ""}" data-log-tab-idx="${i}">${escHtml(a.category)} (${Number(a.sample_lines || 0)}行)</button>`
            )
            .join("");
        }
        const firstWithSample = currentArchives.findIndex((a) => !!a.sample_text);
        selectArchiveTab(firstWithSample >= 0 ? firstWithSample : 0);
      } catch (err) {
        if (subEl) subEl.textContent = `读取失败：${err.message}`;
      }
    };

    const closeLogsModal = () => {
      if (modal.hidden) return;
      modal.hidden = true;
      if (lastOpener && typeof lastOpener.focus === "function") {
        lastOpener.focus();
      }
      lastOpener = null;
    };

    document.addEventListener("click", (event) => {
      const closeEl = closest(event.target, "[data-logs-modal-close]");
      if (closeEl) {
        closeLogsModal();
        return;
      }
      const tabBtn = closest(event.target, "[data-log-tab-idx]");
      if (tabBtn) {
        selectArchiveTab(Number(tabBtn.getAttribute("data-log-tab-idx") || 0));
        return;
      }
      const openBtn = closest(event.target, "[data-open-server-logs]");
      if (openBtn) {
        openLogsModal(openBtn.getAttribute("data-open-server-logs") || "", openBtn);
      }
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !modal.hidden) closeLogsModal();
    });

    // Inline filter for TheWake modelhub-backend Blue-Green spotlight console
    const mhViewer = document.getElementById("mhBlueGreenViewer");
    const mhSearch = document.getElementById("mhBgSearchInput");
    const mhTabsWrap = document.getElementById("mhBgSlotTabs");
    if (mhViewer) {
      const fullLogText = mhViewer.textContent || "";
      let activeSlotFilter = "all";

      const applyMhFilter = () => {
        const kw = mhSearch ? String(mhSearch.value || "").trim().toLowerCase() : "";
        const lines = fullLogText.split(/\r?\n/);
        const filtered = lines.filter((ln) => {
          if (ln.startsWith("#")) return activeSlotFilter === "all" && !kw;
          if (!ln.trim()) return false;
          if (activeSlotFilter !== "all" && !ln.includes(`[${activeSlotFilter}`)) {
            return false;
          }
          if (kw && !ln.toLowerCase().includes(kw)) {
            return false;
          }
          return true;
        });
        mhViewer.textContent = filtered.length
          ? filtered.join("\n")
          : `当前筛选条件下无匹配行（槽位: ${activeSlotFilter}，关键词: ${kw || "无"}）`;
      };

      if (mhTabsWrap) {
        mhTabsWrap.addEventListener("click", (ev) => {
          const btn = closest(ev.target, "[data-mh-slot-filter]");
          if (!btn) return;
          activeSlotFilter = btn.getAttribute("data-mh-slot-filter") || "all";
          qsa("[data-mh-slot-filter]", mhTabsWrap).forEach((b) => b.classList.toggle("active", b === btn));
          applyMhFilter();
        });
      }
      if (mhSearch) {
        mhSearch.addEventListener("input", applyMhFilter);
      }
    }
  })();
})();
