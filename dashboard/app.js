/* Muse 日本株 仮想売買 静的ダッシュボード
 * セキュリティ方針: innerHTML / outerHTML / document.write / alert 等を一切使用せず、
 * すべて createElement + textContent + replaceChildren で安全にDOMを構築する。
 */

"use strict";

const DATA_URL = "../user_data/dashboard.json";
const CHART_PALETTE = [
  "#38bdf8",
  "#34d399",
  "#a78bfa",
  "#fbbf24",
  "#fb7185",
  "#f97316",
  "#2dd4bf",
  "#818cf8",
  "#e879f9",
  "#64748b",
];

let equityChartInstance = null;
let allocationChartInstance = null;

function formatYen(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return "-";
  }
  return `${Math.round(value).toLocaleString("ja-JP")}円`;
}

function formatSignedYen(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return "-";
  }
  const rounded = Math.round(value);
  const prefix = rounded > 0 ? "+" : "";
  return `${prefix}${rounded.toLocaleString("ja-JP")}円`;
}

function formatSignedPct(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return "-";
  }
  const prefix = value > 0 ? "+" : "";
  return `${prefix}${value.toFixed(2)}%`;
}

function formatDateTimeJst(isoString) {
  if (!isoString || typeof isoString !== "string") {
    return "-";
  }
  return isoString.replace("T", " ").slice(0, 19);
}

function createTextCell(text, className) {
  const td = document.createElement("td");
  if (className) {
    td.className = className;
  }
  td.textContent = text;
  return td;
}

function createEmptyRow(colSpan, message) {
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = colSpan;
  td.className = "empty-cell";
  td.textContent = message;
  tr.appendChild(td);
  return tr;
}

function showBanner(message, variant, showFilePicker) {
  const banner = document.getElementById("bannerArea");
  const msgEl = document.getElementById("bannerMessage");
  const pickerLabel = document.getElementById("filePickerLabel");

  banner.classList.remove("hidden", "banner-danger", "banner-warn");
  if (variant === "danger") {
    banner.classList.add("banner-danger");
  } else if (variant === "warn") {
    banner.classList.add("banner-warn");
  }
  msgEl.textContent = message;

  if (showFilePicker) {
    pickerLabel.classList.remove("hidden");
  } else {
    pickerLabel.classList.add("hidden");
  }
}

function hideBanner() {
  const banner = document.getElementById("bannerArea");
  banner.classList.add("hidden");
}

function setStatusBadge(season) {
  const badge = document.getElementById("seasonBadge");
  badge.className = "status-pill";

  if (!season) {
    badge.classList.add("status-neutral");
    badge.textContent = "未初期化";
    return;
  }

  const labelPrefix = `Season ${season.season_id}`;
  if (season.status === "ACTIVE") {
    badge.classList.add("status-active");
    badge.textContent = `${labelPrefix} ・ 運用中 (ACTIVE)`;
  } else if (season.status === "BANKRUPT") {
    badge.classList.add("status-bankrupt");
    badge.textContent = `${labelPrefix} ・ 強制退場 (BANKRUPT)`;
  } else {
    badge.classList.add("status-closed");
    badge.textContent = `${labelPrefix} ・ 終了 (${season.status})`;
  }
}

function renderKpis(data) {
  const portfolio = data.portfolio;
  const rules = data.rules || {};
  const initialCash = Number(rules.initial_cash || 1000000);
  const threshold = Number(rules.bankrupt_threshold || 300000);

  const equityEl = document.getElementById("kpiTotalEquity");
  const pnlEl = document.getElementById("kpiTotalPnl");
  const cashEl = document.getElementById("kpiCash");
  const cashWeightEl = document.getElementById("kpiCashWeight");
  const mvEl = document.getElementById("kpiMarketValue");
  const posCountEl = document.getElementById("kpiPositionsCount");
  const marginEl = document.getElementById("kpiBankruptMargin");
  const progressBar = document.getElementById("survivalProgressBar");

  if (!portfolio) {
    equityEl.textContent = "-";
    pnlEl.textContent = "init-season を実行してください";
    cashEl.textContent = "-";
    cashWeightEl.textContent = "-";
    mvEl.textContent = "-";
    posCountEl.textContent = "-";
    marginEl.textContent = "-";
    progressBar.style.width = "0%";
    return;
  }

  equityEl.textContent = formatYen(portfolio.total_equity);
  pnlEl.textContent = `${formatSignedYen(portfolio.total_pnl)} (${formatSignedPct(portfolio.total_return_pct)})`;
  pnlEl.className = "kpi-sub";
  if (portfolio.total_pnl > 0) {
    pnlEl.classList.add("positive");
  } else if (portfolio.total_pnl < 0) {
    pnlEl.classList.add("negative");
  }

  cashEl.textContent = formatYen(portfolio.cash);
  cashWeightEl.textContent = `総資産比率 ${Number(portfolio.cash_weight_pct || 0).toFixed(1)}%`;

  mvEl.textContent = formatYen(portfolio.market_value);
  const count = Array.isArray(portfolio.positions) ? portfolio.positions.length : 0;
  posCountEl.textContent = `保有銘柄数: ${count}銘柄`;

  const margin = Number(portfolio.distance_to_bankrupt_yen || 0);
  marginEl.textContent = margin >= 0 ? `あと ${formatYen(margin)}` : `ライン割れ (${formatSignedYen(margin)})`;
  marginEl.className = "kpi-value";
  if (margin < 0) {
    marginEl.classList.add("negative");
  } else if (margin < 200000) {
    marginEl.classList.add("negative");
  }

  // セーフティバー（30万円=0%, 100万円以上=100%）
  const denominator = Math.max(initialCash - threshold, 1);
  const ratio = Math.max(0, Math.min(100, (margin / denominator) * 100));
  progressBar.style.width = `${ratio.toFixed(1)}%`;
  progressBar.className = "progress-fill";
  if (ratio < 25) {
    progressBar.classList.add("level-danger");
  } else if (ratio < 55) {
    progressBar.classList.add("level-warn");
  }
}

function renderEquityChart(data) {
  if (typeof window.Chart !== "function") {
    return;
  }
  const canvas = document.getElementById("equityChart");
  const ctx = canvas.getContext("2d");

  if (equityChartInstance) {
    equityChartInstance.destroy();
    equityChartInstance = null;
  }

  const curve = Array.isArray(data.equity_curve) ? data.equity_curve : [];
  const rules = data.rules || {};
  const initialCash = Number(rules.initial_cash || 1000000);
  const threshold = Number(rules.bankrupt_threshold || 300000);

  const labels = curve.map((p) => String(p.date || ""));
  const equities = curve.map((p) => Number(p.total_equity || 0));
  const initialLine = labels.map(() => initialCash);
  const bankruptLine = labels.map(() => threshold);

  equityChartInstance = new window.Chart(ctx, {
    type: "line",
    data: {
      labels,
      datasets: [
        {
          label: "総資産 (円)",
          data: equities,
          borderColor: "#38bdf8",
          backgroundColor: "rgba(56, 189, 248, 0.14)",
          borderWidth: 2.5,
          fill: true,
          tension: 0.2,
          pointRadius: 3,
          pointHoverRadius: 5,
        },
        {
          label: "初期資金 (100万円)",
          data: initialLine,
          borderColor: "rgba(147, 164, 195, 0.65)",
          borderDash: [6, 6],
          borderWidth: 1.5,
          pointRadius: 0,
          fill: false,
        },
        {
          label: "強制退場ライン (30万円)",
          data: bankruptLine,
          borderColor: "rgba(251, 113, 133, 0.85)",
          borderDash: [4, 4],
          borderWidth: 1.5,
          pointRadius: 0,
          fill: false,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: {
          labels: { color: "#cbd5e1", boxWidth: 12 },
        },
      },
      scales: {
        x: {
          ticks: { color: "#93a4c3", maxRotation: 45 },
          grid: { color: "rgba(35, 51, 84, 0.45)" },
        },
        y: {
          ticks: {
            color: "#93a4c3",
            callback: (val) => `${Math.round(Number(val) / 10000)}万`,
          },
          grid: { color: "rgba(35, 51, 84, 0.45)" },
          suggestedMin: 200000,
        },
      },
    },
  });
}

function renderAllocationChart(data) {
  if (typeof window.Chart !== "function") {
    return;
  }
  const canvas = document.getElementById("allocationChart");
  const ctx = canvas.getContext("2d");

  if (allocationChartInstance) {
    allocationChartInstance.destroy();
    allocationChartInstance = null;
  }

  const portfolio = data.portfolio;
  const labels = [];
  const values = [];
  const colors = [];

  if (portfolio) {
    const positions = Array.isArray(portfolio.positions) ? portfolio.positions : [];
    positions.forEach((pos, idx) => {
      labels.push(`${pos.ticker} ${pos.name}`);
      values.push(Math.max(0, Number(pos.market_value || 0)));
      colors.push(CHART_PALETTE[idx % (CHART_PALETTE.length - 1)]);
    });

    if (Number(portfolio.cash || 0) > 0 || values.length === 0) {
      labels.push("現金 (JPY)");
      values.push(Math.max(0, Number(portfolio.cash || 0)));
      colors.push("#475569");
    }
  }

  allocationChartInstance = new window.Chart(ctx, {
    type: "doughnut",
    data: {
      labels,
      datasets: [
        {
          data: values,
          backgroundColor: colors,
          borderColor: "#111b2e",
          borderWidth: 2,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "62%",
      plugins: {
        legend: {
          position: "bottom",
          labels: { color: "#cbd5e1", boxWidth: 11, font: { size: 11 } },
        },
      },
    },
  });
}

function renderPositionsTable(data) {
  const tbody = document.getElementById("positionsBody");
  tbody.replaceChildren();

  const positions = data.portfolio && Array.isArray(data.portfolio.positions)
    ? data.portfolio.positions
    : [];

  if (positions.length === 0) {
    tbody.appendChild(createEmptyRow(8, "現在保有している銘柄はありません（100%現金）"));
    return;
  }

  positions.forEach((pos) => {
    const tr = document.createElement("tr");
    tr.appendChild(createTextCell(String(pos.ticker || ""), ""));
    tr.appendChild(createTextCell(String(pos.name || ""), ""));
    tr.appendChild(createTextCell(`${Number(pos.shares || 0).toLocaleString("ja-JP")}株`, "num"));
    tr.appendChild(createTextCell(formatYen(Number(pos.avg_cost || 0)), "num"));
    tr.appendChild(createTextCell(formatYen(Number(pos.last_price || 0)), "num"));
    tr.appendChild(createTextCell(formatYen(Number(pos.market_value || 0)), "num"));

    const pnlVal = Number(pos.unrealized_pnl || 0);
    const pnlPct = Number(pos.unrealized_pnl_pct || 0);
    const pnlClass = pnlVal > 0 ? "num positive" : pnlVal < 0 ? "num negative" : "num muted";
    tr.appendChild(
      createTextCell(`${formatSignedYen(pnlVal)} (${formatSignedPct(pnlPct)})`, pnlClass)
    );
    tr.appendChild(createTextCell(`${Number(pos.weight_pct || 0).toFixed(1)}%`, "num"));
    tbody.appendChild(tr);
  });
}

function renderPendingTable(data) {
  const tbody = document.getElementById("pendingBody");
  tbody.replaceChildren();

  const pending = Array.isArray(data.pending_orders) ? data.pending_orders : [];
  if (pending.length === 0) {
    tbody.appendChild(createEmptyRow(6, "現在、翌営業日約定待ちの注文はありません"));
    return;
  }

  pending.forEach((order) => {
    const tr = document.createElement("tr");
    tr.appendChild(createTextCell(String(order.order_date || "-"), ""));
    tr.appendChild(createTextCell(String(order.target_exec_date || "-"), ""));

    const sideTd = document.createElement("td");
    const sideBadge = document.createElement("span");
    const isBuy = order.side === "BUY";
    sideBadge.className = `side-badge ${isBuy ? "side-buy" : "side-sell"}`;
    sideBadge.textContent = isBuy ? "BUY" : "SELL";
    sideTd.appendChild(sideBadge);
    tr.appendChild(sideTd);

    tr.appendChild(createTextCell(`${order.ticker || ""} ${order.name || ""}`, ""));

    const sizeText = order.budget_yen != null
      ? `予算 ${formatYen(Number(order.budget_yen))}`
      : `${Number(order.requested_shares || 0).toLocaleString("ja-JP")}株`;
    tr.appendChild(createTextCell(sizeText, "num"));
    tr.appendChild(createTextCell(String(order.reason || "-"), "reason-cell"));
    tbody.appendChild(tr);
  });
}

function renderTradesTable(data) {
  const tbody = document.getElementById("tradesBody");
  const note = document.getElementById("tradesCountNote");
  tbody.replaceChildren();

  const trades = Array.isArray(data.trades) ? data.trades : [];
  note.textContent = `全 ${trades.length} 件`;

  if (trades.length === 0) {
    tbody.appendChild(createEmptyRow(8, "まだ約定済みの売買履歴はありません"));
    return;
  }

  trades.forEach((trade) => {
    const tr = document.createElement("tr");
    tr.appendChild(createTextCell(String(trade.trade_date || "-"), ""));

    const sideTd = document.createElement("td");
    const badge = document.createElement("span");
    const isBuy = trade.side === "BUY";
    badge.className = `side-badge ${isBuy ? "side-buy" : "side-sell"}`;
    badge.textContent = isBuy ? "BUY" : "SELL";
    sideTd.appendChild(badge);
    tr.appendChild(sideTd);

    tr.appendChild(createTextCell(`${trade.ticker || ""} ${trade.name || ""}`, ""));
    tr.appendChild(createTextCell(`${Number(trade.shares || 0).toLocaleString("ja-JP")}株`, "num"));
    tr.appendChild(createTextCell(formatYen(Number(trade.price || 0)), "num"));
    tr.appendChild(createTextCell(formatYen(Number(trade.gross_amount || 0)), "num"));

    if (trade.realized_pnl == null) {
      tr.appendChild(createTextCell("-", "num muted"));
    } else {
      const rpnl = Number(trade.realized_pnl);
      const cls = rpnl > 0 ? "num positive" : rpnl < 0 ? "num negative" : "num muted";
      tr.appendChild(createTextCell(formatSignedYen(rpnl), cls));
    }

    tr.appendChild(createTextCell(String(trade.reason || "-"), "reason-cell"));
    tbody.appendChild(tr);
  });
}

function renderSeasonsTable(data) {
  const tbody = document.getElementById("seasonsBody");
  tbody.replaceChildren();

  const seasons = Array.isArray(data.seasons_history) ? data.seasons_history : [];
  if (seasons.length === 0) {
    tbody.appendChild(createEmptyRow(7, "シーズン履歴はまだありません"));
    return;
  }

  seasons.forEach((s) => {
    const tr = document.createElement("tr");
    tr.appendChild(createTextCell(`Season ${s.season_id}`, ""));

    const stTd = document.createElement("td");
    const pill = document.createElement("span");
    pill.className = "status-pill";
    if (s.status === "ACTIVE") {
      pill.classList.add("status-active");
    } else if (s.status === "BANKRUPT") {
      pill.classList.add("status-bankrupt");
    } else {
      pill.classList.add("status-closed");
    }
    pill.textContent = String(s.status || "-");
    stTd.appendChild(pill);
    tr.appendChild(stTd);

    tr.appendChild(createTextCell(formatDateTimeJst(s.started_at), ""));
    tr.appendChild(createTextCell(formatDateTimeJst(s.ended_at), ""));
    tr.appendChild(createTextCell(formatYen(Number(s.initial_cash || 0)), "num"));
    tr.appendChild(createTextCell(formatYen(Number(s.final_equity || 0)), "num"));

    const ret = Number(s.return_pct || 0);
    const cls = ret > 0 ? "num positive" : ret < 0 ? "num negative" : "num muted";
    tr.appendChild(createTextCell(formatSignedPct(ret), cls));
    tbody.appendChild(tr);
  });
}

function renderDashboard(data) {
  hideBanner();
  const updatedEl = document.getElementById("updatedAt");
  updatedEl.textContent = `更新日時 (JST): ${formatDateTimeJst(data.generated_at)}`;

  const season = data.current_season || null;
  setStatusBadge(season);

  if (season && season.status === "BANKRUPT") {
    showBanner(
      `シーズン ${season.season_id} は総資産30万円未満となり強制退場（BANKRUPT）しました。次シーズンを開始するには init-season を実行してください。`,
      "danger",
      false
    );
  }

  renderKpis(data);
  renderEquityChart(data);
  renderAllocationChart(data);
  renderPositionsTable(data);
  renderPendingTable(data);
  renderTradesTable(data);
  renderSeasonsTable(data);
}

async function loadFromDefaultUrl() {
  try {
    const resp = await fetch(DATA_URL, { cache: "no-store" });
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}`);
    }
    const payload = await resp.json();
    renderDashboard(payload);
  } catch (_err) {
    showBanner(
      "../user_data/dashboard.json を自動読み込みできませんでした。init-season 実行済みか確認するか、ローカル直接表示の場合は右のボタンから dashboard.json を選択してください。",
      "warn",
      true
    );
  }
}

function handleLocalFileUpload(event) {
  const input = event.target;
  if (!input.files || input.files.length === 0) {
    return;
  }
  const file = input.files[0];
  if (file.size > 5 * 1024 * 1024) {
    showBanner("ファイルサイズが上限（5MB）を超えています。", "danger", true);
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    try {
      const parsed = JSON.parse(String(reader.result || ""));
      renderDashboard(parsed);
    } catch (_parseErr) {
      showBanner("選択されたファイルは有効な JSON 形式ではありません。", "danger", true);
    }
  };
  reader.readAsText(file, "utf-8");
}

document.addEventListener("DOMContentLoaded", () => {
  const reloadBtn = document.getElementById("reloadBtn");
  const fileInput = document.getElementById("jsonFileInput");

  reloadBtn.addEventListener("click", () => {
    void loadFromDefaultUrl();
  });
  fileInput.addEventListener("change", handleLocalFileUpload);

  void loadFromDefaultUrl();
});
