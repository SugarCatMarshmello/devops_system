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

  // Global layout width toggle (normal / wide)
  (function () {
    const key = "ops_layout_width";
    const apply = (value) => {
      document.body.classList.toggle("layout-wide", value === "wide");
    };

    const initial = window.localStorage.getItem(key) || "normal";
    apply(initial);

    const toggle = document.getElementById("layoutWidthToggle");
    if (!toggle) return;
    toggle.addEventListener("click", () => {
      const current = window.localStorage.getItem(key) || "normal";
      const next = current === "wide" ? "normal" : "wide";
      window.localStorage.setItem(key, next);
      apply(next);
    });
  })();

  // Sidebar collapse (desktop) + drawer (mobile)
  (function () {
    const sidebarToggle = document.getElementById("sidebarToggle");
    const drawerToggle = document.getElementById("drawerToggle");
    const storageKey = "ops_sidebar_collapsed";

    const setCollapsed = (collapsed) => {
      if (collapsed) document.body.classList.add("sidebar-collapsed");
      else document.body.classList.remove("sidebar-collapsed");
      window.localStorage.setItem(storageKey, collapsed ? "1" : "0");
    };

    const setDrawerOpen = (open) => {
      if (open) document.body.classList.add("sidebar-drawer-open");
      else document.body.classList.remove("sidebar-drawer-open");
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
      if (event.key === "Escape") {
        setDrawerOpen(false);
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
    }, 900);
  };

  document.addEventListener("click", (event) => {
    const button = closest(event.target, "[data-copy]");
    if (!button) return;

    const text = button.getAttribute("data-copy") || "";
    copy(text).then((ok) => flash(button, ok ? "✓" : "!"));
  });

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
    el.classList.remove("badge-ok", "badge-warn", "badge-danger", "badge-soft");
    if (type === "ok") el.classList.add("badge-ok");
    else if (type === "warn") el.classList.add("badge-warn");
    else if (type === "danger") el.classList.add("badge-danger");
    else el.classList.add("badge-soft");
    el.textContent = text;
  };

  // Generic vendor status badges (works on any page).
  document.querySelectorAll("[data-vendor-status]").forEach((el) => {
    const raw = (el.textContent || "").trim().toLowerCase();
    if (raw.includes("ok") || raw.includes("success")) setBadge(el, "ok", el.textContent || "ok");
    else if (raw.includes("warn")) setBadge(el, "warn", el.textContent || "warn");
    else if (raw.includes("error") || raw.includes("fail")) setBadge(el, "danger", el.textContent || "error");
    else setBadge(el, "soft", el.textContent || "unknown");
  });

  // Toggle switches (submit "true"/"false" via hidden inputs).
  const syncSwitch = (switchEl) => {
    const key = switchEl.getAttribute("data-toggle-key") || "";
    const input = key ? document.querySelector(`[data-toggle-input="${key}"]`) : null;
    const pressed = switchEl.getAttribute("aria-pressed") === "true";
    if (pressed) switchEl.classList.add("is-on");
    else switchEl.classList.remove("is-on");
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

  // Confirm prompts for dangerous actions.
  document.addEventListener("submit", (event) => {
    const form = event.target && event.target.tagName === "FORM" ? event.target : null;
    if (!form) return;
    const message = form.getAttribute("data-confirm");
    if (!message) return;
    if (!window.confirm(message)) {
      event.preventDefault();
      event.stopPropagation();
    }
  });

  // Loading state for POST forms (generic).
  document.querySelectorAll("form[data-loading-form]").forEach((form) => {
    form.addEventListener("submit", () => {
      // Do not disable inputs/selects here; disabled controls won't be included in form submission.
      form.querySelectorAll("button").forEach((button) => {
        if (button.hasAttribute("data-loading-button")) {
          button.classList.add("is-loading");
        }
        button.disabled = true;
      });
    });
  });

  // Dashboard widget layout (Zabbix-like, stored in localStorage)
  (function () {
    const grid = qs("[data-dashboard-grid]");
    if (!grid) return;

    const pageKey = (grid.getAttribute("data-dashboard-key") || "dashboard").trim() || "dashboard";
    const storageKey = `ops_dashboard_layout_v1:${pageKey}`;
    const allowedSpans = new Set(["3", "4", "6", "8", "12"]);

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
      // append any new widgets not in stored order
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
      if (card.querySelector(".widget-tools")) return;
      const tools = document.createElement("div");
      tools.className = "widget-tools";
      tools.innerHTML = `\n        <div class=\"widget-tools-left\">\n          <span class=\"widget-handle\" title=\"拖拽移动\">⋮⋮ 拖拽</span>\n          <span class=\"muted\" style=\"font-size:12px;\">模块布局</span>\n        </div>\n        <div class=\"widget-tools-right\">\n          <button class=\"btn btn-ghost btn-xs\" type=\"button\" data-span=\"3\">S</button>\n          <button class=\"btn btn-ghost btn-xs\" type=\"button\" data-span=\"6\">M</button>\n          <button class=\"btn btn-ghost btn-xs\" type=\"button\" data-span=\"12\">L</button>\n          <button class=\"btn btn-ghost btn-xs\" type=\"button\" data-hide=\"1\">隐藏</button>\n        </div>\n      `;
      card.insertBefore(tools, card.firstChild);
    };

    const setEditMode = (on) => {
      document.body.classList.toggle("dashboard-edit", !!on);
      qsa(".bento-card[data-widget]", grid).forEach((card) => {
        ensureTools(card);
        card.setAttribute("draggable", on ? "true" : "false");
      });
      if (on) {
        // In edit mode, keep hidden widgets visible (dimmed) to allow unhide
        qsa(".bento-card.widget-hidden", grid).forEach((card) => {
          // nothing; CSS handles it
        });
      }
    };

    let editing = false;
    const editBtn = qs("[data-dashboard-edit-toggle]");
    const resetBtn = qs("[data-dashboard-reset]");
    if (editBtn) {
      editBtn.addEventListener("click", () => {
        editing = !editing;
        setEditMode(editing);
        editBtn.textContent = editing ? "完成" : "自定义布局";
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

    // Tools actions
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

    // Drag & drop reorder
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
      const dragging = draggedId ? qs(`.bento-card[data-widget=\"${draggedId}\"]`, grid) : null;
      if (!dragging || dragging === over) return;

      const rect = over.getBoundingClientRect();
      const before = event.clientY < rect.top + rect.height / 2;
      if (before) grid.insertBefore(dragging, over);
      else grid.insertBefore(dragging, over.nextSibling);
    });
  })();

  // Assets page enhancement (optional; page may not exist)
  (function () {
    const table = document.getElementById("assetsTable");
    if (!table) return;

    const tableWrap = closest(table, ".table-wrap") || table.parentElement;
    const colEls = Array.from(table.querySelectorAll("colgroup col[data-col]"));
    const colByKey = new Map(colEls.map((c) => [c.getAttribute("data-col"), c]));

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
        // canvas font: style weight size family
        return `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
      };

      const letterSpacingOf = (el) => {
        const cs = window.getComputedStyle(el);
        const ls = cs.letterSpacing;
        return ls && ls.endsWith("px") ? parsePx(ls) : 0;
      };

      const textWidth = (text, sampleEl) => {
        const t = String(text || "");
        if (!t) return 0;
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
      const pad = samples.cellPad + 16; // extra breathing room

      const maxRows = Math.min(visibleRows.length, 600);
      const rows = visibleRows.slice(0, maxRows);

      const maxOf = (vals) => vals.reduce((m, v) => (v > m ? v : m), 0);

      let assetMax = measure.textWidth("资产", samples.th);
      let accountMax = measure.textWidth("账号", samples.th);
      let typeMax = measure.textWidth("类型", samples.th);
      let expiredMax = measure.textWidth("到期时间", samples.th);

      rows.forEach((row) => {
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

      // Soft caps to avoid pathological widths; horizontal scroll is acceptable.
      const assetW = Math.min(Math.max(assetMax + pad, 420), 1400);
      const accountW = Math.min(Math.max(accountMax + pad, 160), 680);
      const typeW = Math.min(Math.max(typeMax + pad, 160), 680);
      const expiredW = Math.min(Math.max(expiredMax + pad, 220), 680);

      const vendorW = 96;
      const remainingW = 92;
      const statusW = 160;
      const actionsW = 92;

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

    document.querySelectorAll("[data-balance-key][data-balance]").forEach((card) => {
      const key = card.getAttribute("data-balance-key") || "";
      const info = balances.get(key);
      if (info && info.value != null && info.value < 50) {
        card.classList.add("is-low-balance");
      }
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
    const expireThresholdDays = parseInt(document.body.getAttribute('data-expire-threshold')) || 30;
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
      else if (remainingDays != null && remainingDays <= expireThresholdDays) setBadge(riskBadge, "warn", "警告");
      else if (remainingDays != null) setBadge(riskBadge, "ok", "正常");
      else setBadge(riskBadge, "soft", "未知");
    });

    // Stats
    const expiringEl = document.querySelector("[data-stat='expiring7']");
    if (expiringEl) expiringEl.textContent = String(expiring7);

    let lowBalanceCount = 0;
    balances.forEach((info) => {
      if (info.value != null && info.value < 50) lowBalanceCount += 1;
    });
    const lowBalanceEl = document.querySelector("[data-stat='lowBalance']");
    if (lowBalanceEl) lowBalanceEl.textContent = String(lowBalanceCount);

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

    const buildOptions = (selectEl, values, keepFirst = true) => {
      if (!selectEl) return;
      const first = keepFirst ? (selectEl.querySelector("option") ? selectEl.querySelector("option").outerHTML : "") : "";
      const current = selectEl.value;
      const list = uniqueSorted(values);
      selectEl.innerHTML = first + list.map((v) => `<option value="${String(v).replace(/\"/g, "&quot;")}">${v}</option>`).join("");
      // restore if possible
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
              const [id, name] = p.split("::");
              const label = name || id;
              return `<option value="${String(id).replace(/\"/g, "&quot;")}">${label}</option>`;
            })
            .join("");
        const has = Array.from(accountSel.options).some((o) => o.value === current);
        if (has) accountSel.value = current;
      }

      buildOptions(typeSel, scope.map(getRowType));
      buildOptions(statusSel, scope.map(getRowStatus));

      // vendor list is static in template, but if it doesn't exist, build it.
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

        // expiring7 for visible rows
        const expiredAt = parseISO(row.getAttribute("data-expired-at") || "");
        if (expiredAt) {
          const remainingDays = diffDays(expiredAt, now);
          if (remainingDays >= 0 && remainingDays <= expireThresholdDays) expiring7Visible += 1;
        }

        const balanceKey = `${rowVendor}:${rowAccount || "0"}`;
        visibleBalanceKeys.add(balanceKey);
      });

      if (countEl) countEl.textContent = String(visible);
      if (totalStatEl) totalStatEl.textContent = String(visible);

      const expiringEl = document.querySelector("[data-stat='expiring7']");
      if (expiringEl) expiringEl.textContent = String(expiring7Visible);

      let lowBalanceCount = 0;
      visibleBalanceKeys.forEach((k) => {
        const info = balances.get(k);
        if (info && info.value != null && info.value < 50) lowBalanceCount += 1;
      });
      const lowBalanceEl = document.querySelector("[data-stat='lowBalance']");
      if (lowBalanceEl) lowBalanceEl.textContent = String(lowBalanceCount);

      autoFitColumns(rows.filter((r) => r.style.display !== "none"));
    };

    refreshFilterOptions();
    applyFilter();

    const refit = debounce(() => autoFitColumns(rows.filter((r) => r.style.display !== "none")), 180);
    window.addEventListener("resize", refit);

    if (search) search.addEventListener("input", applyFilter);
    if (vendorSel) vendorSel.addEventListener("change", () => { refreshFilterOptions(); applyFilter(); });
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

    // Detail modal
    const modal = document.getElementById("assetDetailModal");
    const modalGrid = document.getElementById("assetDetailGrid");
    const modalSub = document.getElementById("assetDetailSub");
    const apiLink = document.getElementById("assetApiLink");
    const copyIdBtn = document.getElementById("assetCopyIdBtn");

    const openModal = (row) => {
      if (!modal || !modalGrid) return;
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
      const balanceInfo = balances.get(`${vendor}:${accountId}`);

      if (modalSub) modalSub.textContent = `${vendor} · ${accountName || "默认账号"} · ${name || resourceId || "—"}`;
      if (apiLink) {
        apiLink.href = `/api/assets/${encodeURIComponent(resourceId)}?vendor=${encodeURIComponent(vendor)}&account_id=${encodeURIComponent(
          accountId
        )}`;
      }
      if (copyIdBtn) copyIdBtn.setAttribute("data-copy", resourceId);

      const items = [
        ["资源 ID", resourceId],
        ["实例名称", name || "-"],
        ["厂商", vendor || "-"],
        ["账号", accountName || "默认账号"],
        ["配置", `${resourceType || "-"} · ${region || "-"}`],
        ["到期时间", expiredAt || "-"],
        ["余额", balanceInfo ? String(balanceInfo.raw || "-") : "-"],
        ["状态", status || "-"],
        ["更新时间", updatedAt || "-"],
      ];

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
      const priceResult = document.getElementById("assetPriceResult");
      if (priceResult) priceResult.textContent = "";

      if (queryPriceBtn) {
        if (vendor === "aliyun") {
          queryPriceBtn.hidden = false;
          queryPriceBtn.onclick = async () => {
            queryPriceBtn.textContent = "查询中...";
            queryPriceBtn.disabled = true;
            if (priceResult) priceResult.textContent = "";
            try {
              const assetRes = await fetch(`/api/assets/${encodeURIComponent(resourceId)}?vendor=${encodeURIComponent(vendor)}&account_id=${encodeURIComponent(accountId)}`);
              const assetData = await assetRes.json();
              if (!assetData.found) throw new Error("资产没有缓存或已失效");
              
              const rawStr = assetData.item.raw_json || "{}";
              const rawJson = JSON.parse(rawStr);
              // RDS stores slightly different than ECS, so we fallback
              const instanceType = rawJson.InstanceType || rawJson.DBInstanceClass || "未知"; 

              const priceRes = await fetch(`/api/cloud/aliyun/price?resource_id=${encodeURIComponent(resourceId)}&resource_type=${encodeURIComponent(resourceType)}&region=${encodeURIComponent(region)}&account_id=${encodeURIComponent(accountId)}`);
              const priceData = await priceRes.json();
              
              if (priceData.ok) {
                const info = priceData.data.PriceInfo || {};
                const price = info.Price || info; // 兼容 ECS 嵌套的 Price 节点与 RDS 直接平铺
                const orig = price.OriginalPrice;
                const trade = price.TradePrice;
                if (orig === undefined && trade === undefined) throw new Error("返回结果无价格数据(可能不支持该资源类型)");
                if (priceResult) priceResult.textContent = `当前续费一月原价/折后: ￥${orig != null ? orig : "--"} / ￥${trade != null ? trade : "--"}`;
              } else {
                throw new Error("API报错: " + JSON.stringify(priceData));
              }
            } catch (err) {
              if (priceResult) priceResult.textContent = `询价异常: ${err.message}`;
            } finally {
              queryPriceBtn.textContent = "查询每月单价";
              queryPriceBtn.disabled = false;
            }
          };
        } else {
          queryPriceBtn.hidden = true;
        }
      }

      modal.hidden = false;
    };

    const closeModal = () => {
      if (!modal) return;
      modal.hidden = true;
    };

    document.addEventListener("click", (event) => {
      const close = closest(event.target, "[data-modal-close]");
      if (close) return closeModal();

      const btn = closest(event.target, "[data-asset-detail]");
      if (!btn) return;
      const row = btn.closest("tr");
      if (row) openModal(row);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closeModal();
    });

    // Export functionality
    const exportMarkdownBtn = document.getElementById("exportMarkdownBtn");
    const exportExcelBtn = document.getElementById("exportExcelBtn");

    const getExportData = () => {
      const grouped = {};
      const visibleRows = Array.from(document.querySelectorAll("#assetsTable tbody tr[data-search]"))
        .filter(r => r.style.display !== "none");
        
      visibleRows.forEach(row => {
        const account = row.getAttribute("data-account-name") || "默认账号";
        if (!grouped[account]) grouped[account] = [];
        grouped[account].push({
          name: row.getAttribute("data-name") || "-",
          resourceId: row.getAttribute("data-resource-id") || "-",
          vendorRaw: row.getAttribute("data-vendor") || "",
          vendor: row.getAttribute("data-vendor") == "aliyun" ? "阿里云" : (row.getAttribute("data-vendor") == "volcengine" ? "火山云" : row.getAttribute("data-vendor")),
          accountId: row.getAttribute("data-account-id") || "0",
          type: row.getAttribute("data-resource-type") || "-",
          region: row.getAttribute("data-region") || "-",
          status: row.getAttribute("data-status") || "-",
          expiredAt: row.getAttribute("data-expired-at") || "-",
        });
      });
      return grouped;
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
        exportMarkdownBtn.textContent = "正在计算价格并生成...";
        exportMarkdownBtn.disabled = true;

        try {
          const grouped = getExportData();
          let totalCost = 0;
          const fetchPromises = [];

          for (const account in grouped) {
              for (const item of grouped[account]) {
                  item.priceStr = "—";
                  item.priceValue = 0;
                  if (item.vendorRaw === "aliyun") {
                      const p = fetch(`/api/cloud/aliyun/price?resource_id=${encodeURIComponent(item.resourceId)}&resource_type=${encodeURIComponent(item.type)}&region=${encodeURIComponent(item.region)}&account_id=${encodeURIComponent(item.accountId)}`)
                        .then(r => r.json())
                        .then(data => {
                            if (data.ok && data.data && data.data.PriceInfo) {
                                let info = data.data.PriceInfo;
                                let priceObj = info.Price || info;
                                let trade = priceObj.TradePrice;
                                if (trade !== undefined && trade !== null) {
                                    item.priceStr = `￥${trade}`;
                                    item.priceValue = parseFloat(trade);
                                }
                            }
                        }).catch(() => {});
                      fetchPromises.push(p);
                  }
              }
          }

          if (fetchPromises.length > 0) {
              await Promise.all(fetchPromises);
          }

          let md = `# 资产导出汇总 (总计金额: ￥${totalCost.toFixed(2)})\n\n`;
          for (const account in grouped) {
            md += `## 账号：${account}\n\n`;
            md += "| 实例名称 | 资源 ID | 厂商 | 类型 | 地域 | 状态 | 到期时间 | 月预估续费价格 |\n";
            md += "|---|---|---|---|---|---|---|---|\n";
            let accountTotal = 0;
            grouped[account].forEach(item => {
              accountTotal += item.priceValue;
              totalCost += item.priceValue;
              md += `| ${item.name} | ${item.resourceId} | ${item.vendor} | ${item.type} | ${item.region} | ${item.status} | ${item.expiredAt} | ${item.priceStr} |\n`;
            });
            md += `| **小计** | | | | | | | **￥${accountTotal.toFixed(2)}** |\n`;
            md += "\n";
          }
          md += `\n### 【整表总计月预估费用】：￥${totalCost.toFixed(2)}\n`;
          downloadFile(md, "assets_export.md", "text/markdown;charset=utf-8;");
        } catch (err) {
            alert("导出失败: " + err.message);
        } finally {
            exportMarkdownBtn.textContent = originalText;
            exportMarkdownBtn.disabled = false;
        }
      });
    }

    if (exportExcelBtn) {
      exportExcelBtn.addEventListener("click", async () => {
        const originalText = exportExcelBtn.textContent;
        exportExcelBtn.textContent = "正在计算价格并生成...";
        exportExcelBtn.disabled = true;

        try {
          const grouped = getExportData();
          let totalCost = 0;
          const fetchPromises = [];

          for (const account in grouped) {
              for (const item of grouped[account]) {
                  item.priceStr = "—";
                  item.priceValue = 0;
                  if (item.vendorRaw === "aliyun") {
                      const p = fetch(`/api/cloud/aliyun/price?resource_id=${encodeURIComponent(item.resourceId)}&resource_type=${encodeURIComponent(item.type)}&region=${encodeURIComponent(item.region)}&account_id=${encodeURIComponent(item.accountId)}`)
                        .then(r => r.json())
                        .then(data => {
                            if (data.ok && data.data && data.data.PriceInfo) {
                                let info = data.data.PriceInfo;
                                let priceObj = info.Price || info;
                                let trade = priceObj.TradePrice;
                                if (trade !== undefined && trade !== null) {
                                    item.priceStr = `￥${trade}`;
                                    item.priceValue = parseFloat(trade);
                                }
                            }
                        }).catch(() => {});
                      fetchPromises.push(p);
                  }
              }
          }

          if (fetchPromises.length > 0) {
              await Promise.all(fetchPromises);
          }

          let html = '<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:x="urn:schemas-microsoft-com:office:excel" xmlns="http://www.w3.org/TR/REC-html40">';
          html += '<head><meta charset="utf-8"><!--[if gte mso 9]><xml><x:ExcelWorkbook><x:ExcelWorksheets><x:ExcelWorksheet><x:Name>Assets</x:Name><x:WorksheetOptions><x:DisplayGridlines/></x:WorksheetOptions></x:ExcelWorksheet></x:ExcelWorksheets></x:ExcelWorkbook></xml><![endif]--></head><body>';
          html += '<h1>资产财务概览</h1>';

          for (const account in grouped) {
            html += `<h2>账号：${account}</h2>`;
            html += '<table border="1"><tr><th>实例名称</th><th>资源 ID</th><th>厂商</th><th>类型</th><th>地域</th><th>状态</th><th>到期时间</th><th>月预估续费价格</th></tr>';
            let accountTotal = 0;
            grouped[account].forEach(item => {
              accountTotal += item.priceValue;
              totalCost += item.priceValue;
              html += `<tr><td>${item.name}</td><td style="mso-number-format:\'\\@\'">${item.resourceId}</td><td>${item.vendor}</td><td>${item.type}</td><td>${item.region}</td><td>${item.status}</td><td>${item.expiredAt}</td><td>${item.priceStr}</td></tr>`;
            });
            html += `<tr><td colspan="7" align="right"><b>小计</b></td><td><b>￥${accountTotal.toFixed(2)}</b></td></tr>`;
            html += '</table><br>';
          }
          
          html = html.replace('<h1>资产财务概览</h1>', `<h1>资产财务概览 (总计金额: ￥${totalCost.toFixed(2)})</h1>`);
          html += `<h2>【整表总计月预估费用】：￥${totalCost.toFixed(2)}</h2>`;
          html += '</body></html>';
          downloadFile(html, "assets_export.xls", "application/vnd.ms-excel");
        } catch (err) {
            alert("导出失败: " + err.message);
        } finally {
            exportExcelBtn.textContent = originalText;
            exportExcelBtn.disabled = false;
        }
      });
    }
  })();
})();
