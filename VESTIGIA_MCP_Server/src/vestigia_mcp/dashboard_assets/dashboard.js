'use strict';

const byId = id => document.getElementById(id);
const number = new Intl.NumberFormat();
const token = window.location.hash.slice(1);
let refreshing = false;
let traffic = null;
const galleryHistory = [];
const galleryHistoryLimit = 6;
let galleryIndex = -1;
let galleryBusy = false;
let galleryImageUrl = null;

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
    byId('gallery-surprise').disabled = true;
    setText('gallery-status', 'Open the current dashboard link from the server console to wake the frog.');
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

function renderGalleryPosition() {
  if (galleryIndex < 0 || galleryIndex >= galleryHistory.length) return;
  byId('gallery-frame').hidden = false;
  byId('gallery-open').disabled = false;
  setText('gallery-caption', 'A Lanternslide picture, kept only in this page session.');
  setText('gallery-position', number.format(galleryIndex + 1) + ' of ' + number.format(galleryHistory.length));
  byId('gallery-back').disabled = galleryIndex <= 0;
  byId('gallery-forward').disabled = galleryIndex >= galleryHistory.length - 1;
}

function showGalleryImage(url) {
  if (galleryImageUrl) URL.revokeObjectURL(galleryImageUrl);
  galleryImageUrl = url;
  byId('gallery-image').src = url;
  byId('gallery-large').src = url;
  renderGalleryPosition();
}

function rememberGalleryImage(imageId, url) {
  galleryHistory.splice(galleryIndex + 1);
  galleryHistory.push(imageId);
  if (galleryHistory.length > galleryHistoryLimit) {
    galleryHistory.shift();
  }
  galleryIndex = galleryHistory.length - 1;
  showGalleryImage(url);
}

async function fetchGalleryImage(imageId) {
  const response = await fetch('/api/gallery/image/' + imageId, {
    headers: {Authorization: 'Bearer ' + token},
    signal: AbortSignal.timeout(20000),
  });
  if (!response.ok) throw new Error('picture unavailable');
  const mimeType = response.headers.get('Content-Type') || '';
  if (!/^image\/(png|jpeg|gif|webp)$/.test(mimeType)) throw new Error('invalid picture type');
  return URL.createObjectURL(await response.blob());
}

async function surprisePicture() {
  if (galleryBusy || !token) return;
  galleryBusy = true;
  byId('gallery-surprise').disabled = true;
  setText('gallery-status', 'The frog is rummaging through the picture pocket…');
  byId('gallery-status').dataset.error = 'false';
  try {
    const dealResponse = await fetch('/api/gallery/surprise', {
      headers: {Authorization: 'Bearer ' + token},
      signal: AbortSignal.timeout(10000),
    });
    if (!dealResponse.ok) throw new Error('deal unavailable');
    const deal = await dealResponse.json();
    if (typeof deal.image_id !== 'string' || !/^[0-9a-f]{64}$/.test(deal.image_id)) {
      throw new Error('invalid picture ID');
    }
    const url = await fetchGalleryImage(deal.image_id);
    rememberGalleryImage(deal.image_id, url);
    setText('gallery-status', 'The frog found one! Use Back and Forward to revisit this session’s little trail.');
  } catch {
    setText('gallery-status', 'The frog couldn’t find a picture just now. The catalog may need attention.');
    byId('gallery-status').dataset.error = 'true';
  } finally {
    galleryBusy = false;
    byId('gallery-surprise').disabled = !token;
  }
}

async function navigateGallery(index) {
  if (galleryBusy || index < 0 || index >= galleryHistory.length || index === galleryIndex) return;
  galleryBusy = true;
  byId('gallery-surprise').disabled = true;
  byId('gallery-back').disabled = true;
  byId('gallery-forward').disabled = true;
  setText('gallery-status', 'The frog is bringing that picture back…');
  try {
    const url = await fetchGalleryImage(galleryHistory[index]);
    galleryIndex = index;
    showGalleryImage(url);
    setText('gallery-status', 'A little picture from this page session.');
  } catch {
    setText('gallery-status', 'The frog couldn’t reopen that picture just now. Try once more?');
    byId('gallery-status').dataset.error = 'true';
  } finally {
    galleryBusy = false;
    byId('gallery-surprise').disabled = !token;
    renderGalleryPosition();
  }
}

byId('refresh').addEventListener('click', refresh);
byId('gallery-surprise').addEventListener('click', surprisePicture);
byId('gallery-back').addEventListener('click', () => navigateGallery(galleryIndex - 1));
byId('gallery-forward').addEventListener('click', () => navigateGallery(galleryIndex + 1));
byId('gallery-open').addEventListener('click', () => {
  if (!galleryImageUrl) return;
  byId('gallery-dialog').showModal();
});
byId('gallery-close').addEventListener('click', () => byId('gallery-dialog').close());
byId('gallery-dialog').addEventListener('click', event => {
  if (event.target === byId('gallery-dialog')) byId('gallery-dialog').close();
});
window.addEventListener('resize', drawTraffic);
window.addEventListener('pagehide', () => {
  if (galleryImageUrl) URL.revokeObjectURL(galleryImageUrl);
});
refresh();
if (token) window.setInterval(refresh, 5000);
