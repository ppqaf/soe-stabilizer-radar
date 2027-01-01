/**
 * Apple-Grade State-Change Motion Utilities
 * - Interruptible numeric tweening with directional polarity flash
 * - Liquid segmented control sliding pill
 * - Native rubber-band Pull-to-Refresh (interruptible, finger-tracking)
 * - Draggable iOS Bottom Sheet with velocity & threshold dismissal + background recess
 */

const REDUCED_MOTION = () =>
  window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const activeTweens = new WeakMap();

/**
 * Smoothly interpolate a numeric DOM node from `fromVal` to `toVal`.
 * Automatically cancels any in-flight tween on the same element (interruptible!).
 */
export function tweenNumber(el, fromVal, toVal, formatter, duration = 360) {
  if (!el || toVal == null || Number.isNaN(toVal)) return;
  const prevRaf = activeTweens.get(el);
  if (prevRaf) cancelAnimationFrame(prevRaf);

  if (REDUCED_MOTION() || fromVal == null || Number.isNaN(fromVal) || Math.abs(toVal - fromVal) < 1e-6) {
    el.textContent = formatter(toVal);
    return;
  }

  // Subtle directional tint flash (red up / green down in A-share polarity)
  const cls = toVal > fromVal ? 'flash-up' : 'flash-down';
  el.classList.remove('flash-up', 'flash-down');
  void el.offsetWidth;
  el.classList.add(cls);

  const start = performance.now();
  const delta = toVal - fromVal;

  function step(now) {
    const t = Math.min(1, (now - start) / duration);
    // Out-cubic matching --ease-spring feel
    const eased = 1 - Math.pow(1 - t, 3);
    el.textContent = formatter(fromVal + delta * eased);
    if (t < 1) {
      activeTweens.set(el, requestAnimationFrame(step));
    } else {
      el.textContent = formatter(toVal);
      activeTweens.delete(el);
    }
  }
  activeTweens.set(el, requestAnimationFrame(step));
}

/**
 * Sync the liquid pill thumb inside a segmented control to the active button.
 */
export function syncSegmentThumb(containerEl, thumbEl, activeSelector = '.segment-btn.active') {
  if (!containerEl || !thumbEl) return;
  const active = containerEl.querySelector(activeSelector);
  if (!active) return;
  const cRect = containerEl.getBoundingClientRect();
  const aRect = active.getBoundingClientRect();
  if (aRect.width === 0) return;
  const offsetX = aRect.left - cRect.left - 3;
  thumbEl.style.width = `${aRect.width}px`;
  thumbEl.style.transform = `translateX(${offsetX}px)`;
}

/**
 * Bind native-feeling rubber-band Pull-to-Refresh on the main scroll container.
 * Fully interruptible if user resumes scrolling.
 */
export function bindPullToRefresh({ scrollEl, indicatorEl, ringEl, labelEl, onRefresh }) {
  if (!scrollEl || !indicatorEl) return;
  const THRESHOLD = 66;
  const CIRCUMFERENCE = 56.55;

  let startY = 0;
  let pulling = false;
  let triggered = false;
  let busy = false;
  let lastPull = 0;

  function resetVisual(delay = 0) {
    setTimeout(() => {
      indicatorEl.classList.remove('visible', 'loading', 'done');
      indicatorEl.style.transform = 'translateY(-28px) scale(0.92)';
      scrollEl.style.transition = 'transform 300ms cubic-bezier(0.22, 1, 0.36, 1)';
      scrollEl.style.transform = 'translateY(0)';
      if (ringEl) ringEl.style.strokeDashoffset = String(CIRCUMFERENCE);
      if (labelEl) labelEl.textContent = '下拉直连刷新行情';
      busy = false;
    }, delay);
  }

  scrollEl.addEventListener(
    'touchstart',
    (e) => {
      if (busy || scrollEl.scrollTop > 2 || e.touches.length !== 1) return;
      startY = e.touches[0].clientY;
      pulling = true;
      triggered = false;
      lastPull = 0;
      scrollEl.style.transition = 'none';
    },
    { passive: true }
  );

  scrollEl.addEventListener(
    'touchmove',
    (e) => {
      if (!pulling || busy) return;
      const rawDy = e.touches[0].clientY - startY;
      if (rawDy <= 0) {
        if (lastPull > 0) {
          indicatorEl.classList.remove('visible');
          scrollEl.style.transform = 'translateY(0)';
          lastPull = 0;
        }
        return;
      }
      if (scrollEl.scrollTop > 2) {
        pulling = false;
        return;
      }

      // Apple rubber-band resistance curve
      const dy = (rawDy * 0.55) / (1 + rawDy / 220);
      lastPull = dy;
      const progress = Math.min(1, dy / THRESHOLD);

      scrollEl.style.transform = `translateY(${dy.toFixed(1)}px)`;
      indicatorEl.classList.add('visible');
      indicatorEl.style.transform = `translateY(${Math.min(12, dy * 0.35 - 12).toFixed(1)}px) scale(${(0.92 + progress * 0.08).toFixed(3)})`;

      if (ringEl) {
        ringEl.style.strokeDashoffset = String((CIRCUMFERENCE * (1 - progress * 0.85)).toFixed(2));
      }

      if (dy >= THRESHOLD && !triggered) {
        triggered = true;
        if (labelEl) labelEl.textContent = '松开同步实时行情';
        if (navigator.vibrate) navigator.vibrate(8);
      } else if (dy < THRESHOLD && triggered) {
        triggered = false;
        if (labelEl) labelEl.textContent = '下拉直连刷新行情';
      }
    },
    { passive: true }
  );

  scrollEl.addEventListener(
    'touchend',
    async () => {
      if (!pulling) return;
      pulling = false;
      if (!triggered) {
        resetVisual(0);
        return;
      }

      busy = true;
      indicatorEl.classList.add('visible', 'loading');
      indicatorEl.style.transform = 'translateY(6px) scale(1)';
      scrollEl.style.transition = 'transform 260ms cubic-bezier(0.22, 1, 0.36, 1)';
      scrollEl.style.transform = 'translateY(52px)';
      if (labelEl) labelEl.textContent = '正在直连同步…';

      try {
        const msg = await onRefresh();
        indicatorEl.classList.remove('loading');
        indicatorEl.classList.add('done');
        if (labelEl) labelEl.textContent = msg || '行情已同步';
        resetVisual(900);
      } catch {
        indicatorEl.classList.remove('loading');
        if (labelEl) labelEl.textContent = '使用本地缓存快照';
        resetVisual(900);
      }
    },
    { passive: true }
  );
}

/**
 * Interactive Draggable iOS Bottom Sheet Controller.
 * Supports 1:1 finger tracking across handle + sticky header, progressive backdrop opacity,
 * velocity dismissal, interruptible backdrop tap, and app-shell recess.
 */
export function createSheetController({ sheetEl, handleEl, extraDragEl, backdropEl, appShellEl, onClose }) {
  let isOpen = false;
  let dragging = false;
  let startY = 0;
  let currentDy = 0;
  let startTime = 0;

  function open() {
    isOpen = true;
    backdropEl.hidden = false;
    backdropEl.style.opacity = '';
    sheetEl.hidden = false;
    sheetEl.style.transform = '';
    requestAnimationFrame(() => {
      backdropEl.classList.add('open');
      sheetEl.classList.add('open');
      appShellEl?.classList.add('recessed');
    });
  }

  function close() {
    if (!isOpen) return;
    isOpen = false;
    backdropEl.style.opacity = '';
    backdropEl.classList.remove('open');
    sheetEl.classList.remove('open', 'dragging');
    sheetEl.style.transform = '';
    appShellEl?.classList.remove('recessed');
    setTimeout(() => {
      if (!isOpen) {
        sheetEl.hidden = true;
        // Only hide backdrop if no other sheet is open
        const anyOpen = document.querySelector('.bottom-sheet.open');
        if (!anyOpen) backdropEl.hidden = true;
        onClose?.();
      }
    }, REDUCED_MOTION() ? 10 : 380);
  }

  const targets = [handleEl, extraDragEl].filter(Boolean);
  if (targets.length === 0) targets.push(sheetEl);

  for (const dragTarget of targets) {
    dragTarget.addEventListener(
      'touchstart',
      (e) => {
        if (!isOpen || e.touches.length !== 1) return;
        if (e.target.closest('button, a, input, select, textarea')) return;
        dragging = true;
        startY = e.touches[0].clientY;
        currentDy = 0;
        startTime = performance.now();
        sheetEl.classList.add('dragging');
      },
      { passive: true }
    );

    dragTarget.addEventListener(
      'touchmove',
      (e) => {
        if (!dragging) return;
        const dy = e.touches[0].clientY - startY;
        // Gentle upward resistance, 1:1 downward tracking
        currentDy = dy < 0 ? dy * 0.18 : dy;
        sheetEl.style.transform = `translate(-50%, ${currentDy.toFixed(1)}px)`;
        if (currentDy > 0) {
          const sheetH = sheetEl.getBoundingClientRect().height || 520;
          const ratio = Math.min(1, currentDy / sheetH);
          backdropEl.style.opacity = String(Math.max(0.15, 1 - ratio * 0.85).toFixed(3));
        }
      },
      { passive: true }
    );

    dragTarget.addEventListener(
      'touchend',
      () => {
        if (!dragging) return;
        dragging = false;
        sheetEl.classList.remove('dragging');
        const dt = Math.max(16, performance.now() - startTime);
        const velocity = currentDy / dt; // px/ms
        const sheetH = sheetEl.getBoundingClientRect().height || 420;
        if (currentDy > sheetH * 0.24 || velocity > 0.52) {
          close();
        } else {
          sheetEl.style.transform = '';
          backdropEl.style.opacity = '';
        }
      },
      { passive: true }
    );
  }

  return { open, close, isOpen: () => isOpen };
}
