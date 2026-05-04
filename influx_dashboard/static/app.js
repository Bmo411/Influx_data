const chartColors = ["#0b8f7a", "#a86508", "#6f5aa8", "#2f7d32", "#26312d", "#b42318", "#56715f", "#8f6b2a"];

const state = {
  config: null,
  source: null,
  records: [],
  selectedFields: new Set(),
  selectedChartField: "go",
};

const el = {};

document.addEventListener("DOMContentLoaded", async () => {
  bindElements();
  bindEvents();
  await loadConfig();
});

function bindElements() {
  [
    "connectionState",
    "connectionText",
    "windowSelect",
    "chartField",
    "plantFilter",
    "hubFilter",
    "nodeFilter",
    "applyButton",
    "fieldBand",
    "lastPoint",
    "rowCount",
    "rateCount",
    "nodeCount",
    "alarmCount",
    "updatedAt",
    "sourceLabel",
    "chartTitle",
    "trendChart",
    "nodesBody",
    "latestBody",
    "errorBanner",
  ].forEach((id) => {
    el[id] = document.getElementById(id);
  });
}

function bindEvents() {
  el.applyButton.addEventListener("click", reconnect);
  el.windowSelect.addEventListener("change", reconnect);
  el.chartField.addEventListener("change", () => {
    state.selectedChartField = el.chartField.value;
    el.chartTitle.textContent = state.selectedChartField;
    renderChart();
  });
}

async function loadConfig() {
  try {
    const response = await fetch("/api/config", { cache: "no-store" });
    state.config = await response.json();
    setupFields(state.config.default_fields || []);
    el.sourceLabel.textContent = `${state.config.influx_bucket || "--"} / ${state.config.influx_measurement || "--"}`;
    if (!state.config.ok) {
      setConnection("error", "Sin configurar");
      showError(`Faltan variables: ${(state.config.missing || []).join(", ")}`);
      return;
    }
    setConnection("pending", "Conectando");
    reconnect();
  } catch (error) {
    setConnection("error", "Sin servidor");
    showError(error.message);
  }
}

function setupFields(fields) {
  const usableFields = fields.length ? fields : ["go", "ls", "ss", "run", "alm"];
  el.fieldBand.replaceChildren();
  el.chartField.replaceChildren();
  state.selectedFields = new Set(usableFields);
  state.selectedChartField = usableFields.includes("go") ? "go" : usableFields[0];

  usableFields.forEach((field) => {
    const option = document.createElement("option");
    option.value = field;
    option.textContent = field;
    option.selected = field === state.selectedChartField;
    el.chartField.appendChild(option);

    const label = document.createElement("label");
    label.className = "field-toggle";
    label.title = `Consultar campo ${field}`;
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = true;
    input.addEventListener("change", () => {
      if (input.checked) {
        state.selectedFields.add(field);
      } else {
        state.selectedFields.delete(field);
      }
      if (!state.selectedFields.has(state.selectedChartField)) {
        state.selectedFields.add(state.selectedChartField);
      }
      reconnect();
    });
    label.append(input, document.createTextNode(field));
    el.fieldBand.appendChild(label);
  });

  el.chartTitle.textContent = state.selectedChartField;
}

function reconnect() {
  hideError();
  if (state.source) {
    state.source.close();
  }
  const params = buildParams();
  state.source = new EventSource(`/api/stream?${params.toString()}`);
  state.source.addEventListener("open", () => setConnection("pending", "Sincronizando"));
  state.source.addEventListener("points", (event) => {
    const payload = JSON.parse(event.data);
    updateData(payload);
    setConnection("live", "En vivo");
  });
  state.source.addEventListener("dashboard-error", (event) => {
    const payload = JSON.parse(event.data);
    setConnection("error", "Error");
    showError(payload.error || "No se pudo consultar InfluxDB");
  });
  state.source.onerror = () => {
    setConnection("error", "Reconectando");
  };
}

function buildParams() {
  const fields = Array.from(state.selectedFields);
  if (!fields.includes(state.selectedChartField)) {
    fields.push(state.selectedChartField);
  }
  const params = new URLSearchParams({
    window: el.windowSelect.value,
    fields: fields.join(","),
    limit: String(state.config?.query_limit || 500),
  });
  setOptional(params, "plant_id", el.plantFilter.value);
  setOptional(params, "hub_id", el.hubFilter.value);
  setOptional(params, "node_id", el.nodeFilter.value);
  return params;
}

function setOptional(params, key, value) {
  const trimmed = value.trim();
  if (trimmed) {
    params.set(key, trimmed);
  }
}

function updateData(payload) {
  if (!payload.ok) {
    showError(payload.error || "Respuesta invalida");
    return;
  }
  state.records = Array.isArray(payload.records) ? payload.records : [];
  el.updatedAt.textContent = payload.queried_at ? formatClock(payload.queried_at) : "--";
  renderStats();
  renderChart();
  renderNodes();
  renderLatestRows();
  hideError();
}

function renderStats() {
  const records = sortedNewest(state.records);
  const latest = records[0];
  const latestMs = latest?.timestamp_ms || Date.now();
  const recentCount = records.filter((record) => latestMs - (record.timestamp_ms || 0) <= 60000).length;
  const latestByNode = latestRecordsByNode(records);
  const activeNodes = Object.keys(latestByNode).length;
  const alarmNodes = Object.values(latestByNode).filter(hasAlarm).length;

  el.lastPoint.textContent = latest ? ageLabel(latest.timestamp_ms) : "--";
  el.rowCount.textContent = String(records.length);
  el.rateCount.textContent = String(recentCount);
  el.nodeCount.textContent = String(activeNodes);
  el.alarmCount.textContent = String(alarmNodes);
}

function renderChart() {
  const canvas = el.trendChart;
  const context = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  canvas.width = Math.max(1, Math.floor(width * dpr));
  canvas.height = Math.max(1, Math.floor(height * dpr));
  context.setTransform(dpr, 0, 0, dpr, 0, 0);
  context.clearRect(0, 0, width, height);

  const field = state.selectedChartField;
  const records = sortedOldest(state.records).filter((record) => Number.isFinite(Number(valueFor(record, field))));
  drawChartFrame(context, width, height);

  if (!records.length) {
    drawCenteredText(context, width, height, "Sin datos numericos");
    return;
  }

  const groups = groupByNode(records).slice(0, chartColors.length);
  const times = records.map((record) => record.timestamp_ms).filter(Boolean);
  const values = records.map((record) => Number(valueFor(record, field)));
  const minTime = Math.min(...times);
  const maxTime = Math.max(...times);
  let minValue = Math.min(...values);
  let maxValue = Math.max(...values);
  if (minValue === maxValue) {
    minValue -= 1;
    maxValue += 1;
  }

  const pad = { left: 54, right: 18, top: 22, bottom: 42 };
  drawYAxis(context, width, height, pad, minValue, maxValue);
  drawXAxis(context, width, height, pad, minTime, maxTime);

  groups.forEach((group, index) => {
    context.beginPath();
    context.strokeStyle = chartColors[index];
    context.lineWidth = 2.2;
    group.records.forEach((record, pointIndex) => {
      const x = scale(record.timestamp_ms, minTime, maxTime, pad.left, width - pad.right);
      const y = scale(Number(valueFor(record, field)), minValue, maxValue, height - pad.bottom, pad.top);
      if (pointIndex === 0) {
        context.moveTo(x, y);
      } else {
        context.lineTo(x, y);
      }
    });
    context.stroke();
    drawLegend(context, group.node, index, width);
  });
}

function drawChartFrame(context, width, height) {
  context.fillStyle = "#fbfcfa";
  context.fillRect(0, 0, width, height);
  context.strokeStyle = "#d8ded5";
  context.lineWidth = 1;
  context.strokeRect(0.5, 0.5, width - 1, height - 1);
}

function drawYAxis(context, width, height, pad, minValue, maxValue) {
  context.fillStyle = "#657169";
  context.font = "12px system-ui, sans-serif";
  context.textAlign = "right";
  context.textBaseline = "middle";
  context.strokeStyle = "#e6ebe2";
  for (let i = 0; i <= 4; i += 1) {
    const y = pad.top + ((height - pad.top - pad.bottom) * i) / 4;
    const value = maxValue - ((maxValue - minValue) * i) / 4;
    context.beginPath();
    context.moveTo(pad.left, y);
    context.lineTo(width - pad.right, y);
    context.stroke();
    context.fillText(compactNumber(value), pad.left - 8, y);
  }
}

function drawXAxis(context, width, height, pad, minTime, maxTime) {
  context.fillStyle = "#657169";
  context.font = "12px system-ui, sans-serif";
  context.textAlign = "center";
  context.textBaseline = "top";
  for (let i = 0; i <= 3; i += 1) {
    const x = pad.left + ((width - pad.left - pad.right) * i) / 3;
    const value = minTime + ((maxTime - minTime) * i) / 3;
    context.fillText(formatClock(value), x, height - pad.bottom + 15);
  }
}

function drawLegend(context, node, index, width) {
  const x = Math.max(78, width - 148);
  const y = 22 + index * 21;
  context.fillStyle = chartColors[index];
  context.fillRect(x, y - 7, 12, 12);
  context.fillStyle = "#26312d";
  context.font = "12px system-ui, sans-serif";
  context.textAlign = "left";
  context.textBaseline = "middle";
  context.fillText(`node ${node}`, x + 18, y);
}

function drawCenteredText(context, width, height, message) {
  context.fillStyle = "#657169";
  context.font = "14px system-ui, sans-serif";
  context.textAlign = "center";
  context.textBaseline = "middle";
  context.fillText(message, width / 2, height / 2);
}

function renderNodes() {
  const rows = Object.values(latestRecordsByNode(sortedNewest(state.records)));
  el.nodesBody.replaceChildren();
  if (!rows.length) {
    el.nodesBody.appendChild(emptyRow(6, "Sin datos"));
    return;
  }
  rows.forEach((record) => {
    const tr = document.createElement("tr");
    tr.append(
      cell(tagFor(record, "node_id") || "--"),
      cell(ageLabel(record.timestamp_ms)),
      cell(valueFor(record, "go")),
      cell(valueFor(record, "ls")),
      pillCell(valueFor(record, "run"), "on"),
      pillCell(valueFor(record, "alm"), hasAlarm(record) ? "alert" : "")
    );
    el.nodesBody.appendChild(tr);
  });
}

function renderLatestRows() {
  const rows = sortedNewest(state.records).slice(0, 100);
  el.latestBody.replaceChildren();
  if (!rows.length) {
    el.latestBody.appendChild(emptyRow(11, "Sin datos"));
    return;
  }
  rows.forEach((record) => {
    const tr = document.createElement("tr");
    tr.append(
      cell(formatDateTime(record.timestamp_ms)),
      cell(tagFor(record, "plant_id")),
      cell(tagFor(record, "hub_id")),
      cell(tagFor(record, "node_id")),
      cell(valueFor(record, "go")),
      cell(valueFor(record, "ls")),
      cell(valueFor(record, "ss")),
      pillCell(valueFor(record, "run"), "on"),
      pillCell(valueFor(record, "alm"), hasAlarm(record) ? "alert" : ""),
      cell(valueFor(record, "packet_seq")),
      cell(valueFor(record, "event_seq"))
    );
    el.latestBody.appendChild(tr);
  });
}

function latestRecordsByNode(records) {
  return records.reduce((acc, record) => {
    const node = tagFor(record, "node_id") || "unknown";
    if (!acc[node]) {
      acc[node] = record;
    }
    return acc;
  }, {});
}

function groupByNode(records) {
  const groups = new Map();
  records.forEach((record) => {
    const node = tagFor(record, "node_id") || "unknown";
    if (!groups.has(node)) {
      groups.set(node, []);
    }
    groups.get(node).push(record);
  });
  return Array.from(groups, ([node, groupedRecords]) => ({ node, records: groupedRecords }));
}

function hasAlarm(record) {
  return ["alm", "ht", "ml", "mo", "door"].some((field) => Number(valueFor(record, field)) === 1);
}

function cell(value) {
  const td = document.createElement("td");
  td.textContent = value === undefined || value === null || value === "" ? "--" : String(value);
  return td;
}

function pillCell(value, mode) {
  const td = document.createElement("td");
  const span = document.createElement("span");
  span.className = `pill ${Number(value) === 1 ? mode : ""}`.trim();
  span.textContent = Number(value) === 1 ? "ON" : "OFF";
  td.appendChild(span);
  return td;
}

function emptyRow(columns, message) {
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = columns;
  td.textContent = message;
  tr.appendChild(td);
  return tr;
}

function valueFor(record, key) {
  return record?.fields ? record.fields[key] : undefined;
}

function tagFor(record, key) {
  return record?.tags ? record.tags[key] : undefined;
}

function sortedNewest(records) {
  return [...records].sort((a, b) => (b.timestamp_ms || 0) - (a.timestamp_ms || 0));
}

function sortedOldest(records) {
  return [...records].sort((a, b) => (a.timestamp_ms || 0) - (b.timestamp_ms || 0));
}

function scale(value, inMin, inMax, outMin, outMax) {
  if (inMax === inMin) {
    return (outMin + outMax) / 2;
  }
  return outMin + ((value - inMin) * (outMax - outMin)) / (inMax - inMin);
}

function compactNumber(value) {
  if (!Number.isFinite(value)) {
    return "--";
  }
  if (Math.abs(value) >= 1000) {
    return Intl.NumberFormat("es-MX", { notation: "compact", maximumFractionDigits: 1 }).format(value);
  }
  return Intl.NumberFormat("es-MX", { maximumFractionDigits: 2 }).format(value);
}

function formatClock(value) {
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "--";
  }
  return date.toLocaleTimeString("es-MX", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function formatDateTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "--";
  }
  return date.toLocaleString("es-MX", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function ageLabel(timestamp) {
  if (!timestamp) {
    return "--";
  }
  const seconds = Math.max(0, Math.round((Date.now() - timestamp) / 1000));
  if (seconds < 60) {
    return `${seconds}s`;
  }
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    return `${minutes}m`;
  }
  return `${Math.floor(minutes / 60)}h`;
}

function setConnection(mode, text) {
  const dot = el.connectionState.querySelector(".dot");
  dot.className = `dot ${mode}`;
  el.connectionText.textContent = text;
}

function showError(message) {
  el.errorBanner.hidden = false;
  el.errorBanner.textContent = message;
}

function hideError() {
  el.errorBanner.hidden = true;
  el.errorBanner.textContent = "";
}

window.addEventListener("resize", () => {
  renderChart();
});
