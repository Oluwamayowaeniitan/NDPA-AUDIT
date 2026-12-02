/* Project author: Oluwamayowa.
 * Browser companion to the server-enforced 24-hour inactivity timeout.
 * Heartbeats are sent only after genuine user interaction, not in the
 * background. The server independently checks session.last_activity.
 */
(() => {
  'use strict';
  const script = document.currentScript;
  if (!script) return;
  const loginUrl = script.dataset.loginUrl;
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
  const idleMs = 24 * 60 * 60 * 1000;
  let expiresAt = Number(script.dataset.expireAt) * 1000;
  let sentAt = 0;
  let inflight = false;
  let expired = false;
  if (!loginUrl || !Number.isFinite(expiresAt) || expiresAt <= 0) return;

  function expire() {
    if (expired) return;
    expired = true;
    window.location.replace(loginUrl);
  }
  function checkExpiry() {
    if (Date.now() >= expiresAt) expire();
  }
  async function onInteraction() {
    if (expired) return;
    const now = Date.now();
    if (now >= expiresAt) { expire(); return; }
    if (inflight || now - sentAt < 60000) return;
    sentAt = now;
    inflight = true;
    try {
      const response = await fetch('/admin/session/heartbeat', {
        method: 'POST', credentials: 'same-origin', redirect: 'manual',
        headers: { 'X-CSRF-Token': csrf || '' }
      });
      if (response.status !== 200 || response.redirected ||
          !(response.headers.get('content-type') || '').includes('application/json')) {
        expire();
      } else {
        const body = await response.json();
        if (body && body.ok === true) expiresAt = Date.now() + idleMs;
        else expire();
      }
    } catch (_) {
      // Do not assume the server accepted the heartbeat. A later interaction
      // retries it; the server's signed session is authoritative.
      sentAt = 0;
    } finally { inflight = false; }
  }
  ['pointerdown', 'keydown', 'scroll', 'touchstart'].forEach(event => {
    window.addEventListener(event, onInteraction, {passive: true});
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) checkExpiry();
  });
  window.setInterval(checkExpiry, 15000);
  checkExpiry();
})();
