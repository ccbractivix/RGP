'use strict';

const BUILDING_CHANNELS = new Set(['building-1', 'building-2', 'building-3']);
const SLIDE_URL = 'https://ccbractivix.github.io/RGP/channel-web/go4launch-special-event-slide.html';
const DEFAULT_API_URL = 'https://go4launch-backend.onrender.com';

async function addSpecialEventSlide(channelId, configuredSlides) {
  if (!BUILDING_CHANNELS.has(channelId)) return configuredSlides;

  const base = (process.env.GO4LAUNCH_API_URL || DEFAULT_API_URL).replace(/\/+$/, '');
  try {
    const response = await fetch(`${base}/api/special-event`, {
      signal: AbortSignal.timeout(8000),
      cache: 'no-store',
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const event = await response.json();
    if (event !== null && (typeof event !== 'object' || Array.isArray(event) ||
        typeof event.title !== 'string' || !event.title.trim() ||
        typeof event.event_datetime !== 'string' || !Number.isFinite(Date.parse(event.event_datetime)))) {
      throw new Error('Invalid special event response');
    }

    const slides = configuredSlides.filter(slide =>
      slide.slide_url !== SLIDE_URL && !slide.slide_url.startsWith(`${SLIDE_URL}?`));
    if (event) {
      const slideUrl = new URL(SLIDE_URL);
      if (base !== DEFAULT_API_URL) slideUrl.searchParams.set('api', base);
      slides.push({
        slide_url: slideUrl.toString(),
        duration_sec: 12,
        label: `Special Event — ${event.title}`,
        display_order: slides.reduce((max, slide) => Math.max(max, slide.display_order || 0), 0) + 1,
      });
    }
    return slides;
  } catch (error) {
    console.error('[channels] Go4launch special event unavailable:', error.message);
    throw error;
  }
}

module.exports = { addSpecialEventSlide };
