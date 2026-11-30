'use strict';

const byId = id => document.getElementById(id);
const number = new Intl.NumberFormat();
const token = window.location.hash.slice(1);
let refreshing = false;
let traffic = null;

function setText(id, text) {
  byId(id).textContent = text;
}

function formatBytes(bytes) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let unit = 0;
  while (unit < units.length - 1 && bytes >= 1024) {
    bytes /= 1024;
    unit++;
  }
  return number.format(Math.round(bytes * 10) / 10) + ' ' + units[unit];
}

function renderRows(id, rows) {
  const elements = rows.map(values => {
    const row = document.createElement('tr');
    for (const value of values) {
      const cell = document.createElement('td');
      cell.textContent = String(value);
      row.append(cell);
    }
    return row;
  });
  byId(id).replaceChildren(...elements);
}

function drawTraffic() {
  if (!traffic) return;
  const canvas = byId('traffic');
  const ctx = canvas.getContext('2d');
  const scale = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  ctx.scale(scale, scale);
  const peak = Math.max(1, ...traffic.map(minute => (minute.received_bytes || 0) + (minute.sent_bytes || 0)));
  const step = width / traffic.length;
  ctx.strokeStyle = '#445047';
  for (const y of [0.5, height / 2, height - 0.5]) {
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(width, y);
    ctx.stroke();
  }
  traffic.forEach((minute, index) => {
    const incoming = ((minute.received_bytes || 0) / peak) * (height - 4);
    const outgoing = ((minute.sent_bytes || 0) / peak) * (height - 4);
    const barWidth = Math.max(1, step - 2);
    ctx.fillStyle = '#a1d7b2';
    ctx.fillRect(index * step, height - incoming, barWidth, incoming);
    ctx.fillStyle = '#f0bf70';
    ctx.fillRect(index * step, height - incoming - outgoing, barWidth, outgoing);
  });
}

function render(report) {
  const totals = report.totals;
  const count = name => number.format(totals[name] || 0);
  const start = new Date(report.started_at).toLocaleString();
  setText('deployment', report.deployment_id + ' · Since ' + start);
  setText('calls', count('tool_calls'));
  setText('errors', count('tool_errors') + ' errors');
  setText('reads', count('file_reads'));
  setText('searches', count('searches'));
  setText('search-detail', count('search_hits') + ' lines returned · ' + count('search_files_scanned') + ' file scans');
  setText('inbound', formatBytes(totals.received_bytes || 0));
  setText('outbound', formatBytes(totals.sent_bytes || 0));
  traffic = report.minutes;
  const sum = key => traffic.reduce((total, minute) => total + (minute[key] || 0), 0);
  setText('traffic-window', 'Last 60 min · ' + formatBytes(sum('received_bytes')) +
    ' in · ' + formatBytes(sum('sent_bytes')) + ' out');
  drawTraffic();
  renderRows('folder-rows', report.folders.map(row => [row.source + ' / ' + (row.folder === '.' ? '(root)' : row.folder), number.format(row.hits)]));
  const untracked = totals.untracked_folder_hits || 0;
  setText('folders-note', untracked ? number.format(untracked) + ' folder hits outside the tracking limit.' :
    (report.folders.length ? 'Up to 30 folders shown.' : 'Waiting for retrievals.'));
  renderRows('tool-rows', report.tools.map(row => [row.name, number.format(row.calls), number.format(row.errors), number.format(row.mean_ms)]));
  setText('tools-note', report.tools.length ? '' : 'Waiting for tool calls.');
  const omitted = totals.measurement_errors || 0;
  setText('updated', 'Updated ' + new Date().toLocaleTimeString() +
    (omitted ? ' · ' + number.format(omitted) + ' messages could not be measured' : ' · refreshes every 5 seconds'));
}

async function refresh() {
  if (refreshing) return;
  if (!token) {
    setText('status', 'Open the full dashboard link from the server console.');
    byId('refresh').disabled = true;
    return;
  }
  refreshing = true;
  byId('refresh').disabled = true;
  try {
    const response = await fetch('/api/metrics', {
      headers: {Authorization: 'Bearer ' + token},
      signal: AbortSignal.timeout(4000),
    });
    if (!response.ok) {
      setText('status', response.status === 401 ? 'Open the current link from the server console.' : 'Metrics unavailable.');
      byId('status').dataset.error = 'true';
      return;
    }
    render(await response.json());
    setText('status', 'Server connected');
    byId('status').dataset.error = 'false';
  } catch {
    setText('status', 'Dashboard disconnected.');
    byId('status').dataset.error = 'true';
  } finally {
    refreshing = false;
    byId('refresh').disabled = false;
  }
}

byId('refresh').addEventListener('click', refresh);
window.addEventListener('resize', drawTraffic);
refresh();
if (token) window.setInterval(refresh, 5000);
