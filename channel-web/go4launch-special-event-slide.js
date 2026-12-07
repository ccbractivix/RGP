'use strict';

const apiBase = (new URLSearchParams(window.location.search).get('api') ||
  document.querySelector('meta[name="api-base"]').getAttribute('content')).replace(/\/+$/, '');
const content = document.getElementById('content');
const text = document.getElementById('text');
const image = document.getElementById('image');

function fitText() {
  let low = 1;
  let high = Math.max(1, window.innerWidth * 0.026);
  while (high - low > 0.25) {
    const size = (low + high) / 2;
    text.style.fontSize = `${size}px`;
    if (text.scrollHeight <= content.clientHeight && text.scrollWidth <= content.clientWidth) low = size;
    else high = size;
  }
  text.style.fontSize = `${low}px`;
}

function renderEvent(event) {
  document.getElementById('title').textContent = event ? event.title : 'No special event is currently published';
  document.getElementById('subtitle').textContent = event?.subtitle || '';
  document.getElementById('location').textContent = event?.location || '';
  document.getElementById('description').textContent = event?.description || '';
  const date = event ? new Date(event.event_datetime) : null;
  document.getElementById('date').textContent = date
    ? `${date.toLocaleDateString('en-US', { timeZone: 'America/New_York', weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' })} - ${date.toLocaleTimeString('en-US', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', timeZoneName: 'short' })}`
    : '';
  image.hidden = !event?.has_image;
  if (event?.has_image) image.src = `${apiBase}/api/special-event/image?t=${Date.now()}`;
  else image.removeAttribute('src');
  fitText();
}

async function refreshEvent() {
  try {
    const response = await fetch(`${apiBase}/api/special-event`, { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const event = await response.json();
    if (event !== null && (typeof event !== 'object' || Array.isArray(event) ||
        typeof event.title !== 'string' || typeof event.event_datetime !== 'string' ||
        !Number.isFinite(Date.parse(event.event_datetime)))) {
      throw new Error('Invalid special event response');
    }
    renderEvent(event);
  } catch (error) {
    console.error('[special-event slide] Failed to load event:', error);
    if (document.getElementById('title').textContent === 'Loading special event…') {
      document.getElementById('title').textContent = 'Special event unavailable';
    }
  }
}

image.addEventListener('error', () => {
  console.error('[special-event slide] Failed to load event image');
  image.hidden = true;
  fitText();
});
window.addEventListener('resize', fitText);
refreshEvent();
setInterval(refreshEvent, 60_000);
