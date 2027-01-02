/**
 * Apple-Grade State-Change Motion Utilities (Unified Grammar)
 * - Interruptible numeric tweening with optional directional polarity flash
 * - Liquid segmented control sliding pill (instant on first paint, spring on change)
 * - Native rubber-band Pull-to-Refresh (interruptible, touchcancel-safe, on-demand GPU layer)
 * - Draggable iOS Bottom Sheet with scroll-top body handoff, proportional app-shell recess,
 *   velocity dismissal, and interruptible open/close lifecycle
 * - Error shake & calm content reveal helpers respecting prefers-reduced-motion
 */

export const MOTION = {
  DUR_PRESS: 130,
  DUR_MICRO: 170,
  DUR_FAST: 220,
  DUR_STD: 300,
  DUR_SHEET: 380,
  EASE_SPRING: 'cubic-bezier(0.22, 1, 0.36, 1)',
  EASE_SNAPPY: 'cubic-bezier(0.2, 0.85, 0.25, 1)',
};

export function prefersReducedMotion() {
  return Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

const activeTweens = new WeakMap();

/**
 * Smoothly interpolate a numeric DOM node from `fromVal` to `toVal`.
 * Automatically cancels any in-flight tween on the same element (100% interruptible).
 */
export function tweenNumber(el, fromVal, toVal, formatter, duration = 300, { flash = true } = {}) {
  if (!el || toVal == null || Number.isNaN(toVal)) return;
  const prevRaf = activeTweens.get(el);
  if (prevRaf) cancelAnimationFrame(prevRaf);

  if (prefersReducedMotion() || fromVal == null || Number.isNaN(fromVal) || Math.abs(toVal - fromVal) < 1e-6) {
    el.textContent = formatter(toVal);
    return;
  }

  if (flash) {
    // Subtle directional tint flash (A-share polarity: red up / green down)
    const cls = toVal > fromVal ? 'flash-up' : 'flash-down';
    el.classList.remove('flash-up', 'flash-down');
    void el.offsetWidth;
    el.classList.add(cls);
  }

  const start = performance.now();
  const delta = toVal - fromVal;

  function step(now) {
    const t = Math.min(1, (now - start) / duration);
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
 * Crisp Apple-style damped horizontal shake to explain invalid input or failure.
 */
export function triggerShake(el) {
  if (!el || prefersReducedMotion()) return;
  el.classList.remove('animate-shake');
  void el.offsetWidth;
  el.classList.add('animate-shake');
  el.addEventListener(
    'animationend',
    () => {
      el.classList.remove('animate-shake');
    },
    { once: true }
  );
}

/**
 * Calm GPU-only fade-lift reveal when async content replaces a skeleton or refreshes.
 */
export function animateContentReveal(el) {
  if (!el || prefersReducedMotion()) return;
  el.classList.remove('content-reveal');
  void el.offsetWidth;
  el.classList.add('content-reveal');
}

/**
 * Sync the liquid pill thumb inside a segmented control to the active button.
 * On first visible paint, positions instantly (zero awkward fly-in from width: 0);
 * on subsequent switches, glides smoothly with --ease-spring.
 */
export function syncSegmentThumb(containerEl, thumbEl, activeSelector = '.segment-btn.active') {
  if (!containerEl || !thumbEl) return;
  const active = containerEl.querySelector(activeSelector);
  if (!active) return;
  const cRect = containerEl.getBoundingClientRect();
  const aRect = active.getBoundingClientRect();
  if (aRect.width === 0) return;
  const offsetX = aRect.left - cRect.left - 3;

  const isFirstPaint = !thumbEl.dataset.thumbReady;
  if (isFirstPaint) {
    thumbEl.classList.add('no-anim');
  }
  thumbEl.style.width = `${aRect.width.toFixed(1)}px`;
  thumbEl.style.transform = `translate3d(${offsetX.toFixed(1)}px, 0, 0)`;
  if (isFirstPaint) {
    void thumbEl.offsetWidth;
    thumbEl.classList.remove('no-anim');
    thumbEl.dataset.thumbReady = '1';
  }
}

/**
 * Bind native-feeling rubber-band Pull-to-Refresh on the main scroll container.
 * Fully interruptible, touchcancel-safe, and promotes GPU layer only while dragging.
 */
export function bindPullToRefresh({ scrollEl, indicatorEl, ringEl, labelEl, onRefresh }) {
  if (!scrollEl || !indicatorEl) return;
  const THRESHOLD = 64;
  const CIRCUMFERENCE = 56.55;

  let startY = 0;
  let pulling = false;
  let triggered = false;
  let busy = false;
  let lastPull = 0;
  let resetTimer = null;

  function clearTransformLater() {
    setTimeout(() => {
      if (!pulling && !busy) {
        scrollEl.style.transition = '';
        scrollEl.style.transform = '';
        scrollEl.style.willChange = '';
      }
    }, MOTION.DUR_STD + 20);
  }

  function resetVisual(delay = 0) {
    clearTimeout(resetTimer);
    resetTimer = setTimeout(() => {
      indicatorEl.classList.remove('visible', 'loading', 'done', 'error');
      indicatorEl.style.transform = 'translate3d(0, -28px, 0) scale(0.92)';
      scrollEl.style.transition = prefersReducedMotion()
        ? 'none'
        : `transform ${MOTION.DUR_STD}ms ${MOTION.EASE_SPRING}`;
      scrollEl.style.transform = 'translate3d(0, 0, 0)';
      if (ringEl) ringEl.style.strokeDashoffset = String(CIRCUMFERENCE);
      if (labelEl) labelEl.textContent = '下拉直连刷新行情';
      busy = false;
      clearTransformLater();
    }, delay);
  }

  scrollEl.addEventListener(
    'touchstart',
    (e) => {
      if (busy || scrollEl.scrollTop > 2 || e.touches.length !== 1) return;
      clearTimeout(resetTimer);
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
          scrollEl.style.transform = 'translate3d(0, 0, 0)';
          lastPull = 0;
        }
        return;
      }
      if (scrollEl.scrollTop > 2) {
        pulling = false;
        return;
      }

      if (lastPull === 0) scrollEl.style.willChange = 'transform';

      // Apple rubber-band resistance curve
      const dy = (rawDy * 0.55) / (1 + rawDy / 220);
      lastPull = dy;
      const progress = Math.min(1, dy / THRESHOLD);

      scrollEl.style.transform = `translate3d(0, ${dy.toFixed(1)}px, 0)`;
      indicatorEl.classList.add('visible');
      indicatorEl.style.transform = `translate3d(0, ${Math.min(12, dy * 0.35 - 12).toFixed(1)}px, 0) scale(${(0.92 + progress * 0.08).toFixed(3)})`;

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

  async function finishPull(cancelled = false) {
    if (!pulling) return;
    pulling = false;
    if (cancelled || !triggered) {
      resetVisual(0);
      return;
    }

    busy = true;
    indicatorEl.classList.add('visible', 'loading');
    indicatorEl.style.transform = 'translate3d(0, 6px, 0) scale(1)';
    scrollEl.style.transition = prefersReducedMotion()
      ? 'none'
      : `transform ${MOTION.DUR_FAST}ms ${MOTION.EASE_SPRING}`;
    scrollEl.style.transform = 'translate3d(0, 52px, 0)';
    if (labelEl) labelEl.textContent = '正在直连同步…';

    try {
      const msg = await onRefresh();
      indicatorEl.classList.remove('loading');
      indicatorEl.classList.add('done');
      if (labelEl) labelEl.textContent = msg || '行情已同步';
      resetVisual(820);
    } catch {
      indicatorEl.classList.remove('loading');
      indicatorEl.classList.add('error');
      if (labelEl) labelEl.textContent = '使用本地缓存快照';
      resetVisual(900);
    }
  }

  scrollEl.addEventListener('touchend', () => finishPull(false), { passive: true });
  scrollEl.addEventListener('touchcancel', () => finishPull(true), { passive: true });
}

/**
 * Interactive Draggable iOS Bottom Sheet Controller.
 * - 1:1 finger tracking across handle, sticky header, AND sheet body when scrolled to top
 * - Proportional backdrop opacity AND background app-shell recess tracking
 * - Velocity & distance dismissal, touchcancel recovery, and fully interruptible open/close
 */
export function createSheetController({ sheetEl, handleEl, extraDragEl, bodyEl, backdropEl, appShellEl, onClose }) {
  let isOpen = false;
  let dragging = false;
  let startY = 0;
  let startX = 0;
  let currentDy = 0;
  let startTime = 0;
  let closeTimer = null;
  let pendingBodyGesture = false;

  function clearInlineStyles() {
    sheetEl.style.transform = '';
    backdropEl.style.opacity = '';
    if (appShellEl) {
      appShellEl.classList.remove('dragging-sheet');
      appShellEl.style.transform = '';
      appShellEl.style.borderRadius = '';
    }
  }

  function open() {
    clearTimeout(closeTimer);
    isOpen = true;
    clearInlineStyles();
    backdropEl.hidden = false;
    sheetEl.hidden = false;
    requestAnimationFrame(() => {
      if (!isOpen) return;
      backdropEl.classList.add('open');
      sheetEl.classList.add('open');
      appShellEl?.classList.add('recessed');
    });
  }

  function close() {
    if (!isOpen) return;
    isOpen = false;
    dragging = false;
    pendingBodyGesture = false;
    clearTimeout(closeTimer);
    clearInlineStyles();
    backdropEl.classList.remove('open');
    sheetEl.classList.remove('open', 'dragging');
    appShellEl?.classList.remove('recessed');
    closeTimer = setTimeout(() => {
      if (!isOpen) {
        sheetEl.hidden = true;
        const anyOpen = document.querySelector('.bottom-sheet.open');
        if (!anyOpen) backdropEl.hidden = true;
        onClose?.();
      }
    }, prefersReducedMotion() ? 10 : MOTION.DUR_SHEET);
  }

  function applyDragFrame(dy) {
    // Gentle rubber-band resistance upward, 1:1 tracking downward
    currentDy = dy < 0 ? dy * 0.16 : dy;
    sheetEl.style.transform = `translate3d(-50%, ${currentDy.toFixed(1)}px, 0)`;

    if (currentDy > 0) {
      const sheetH = sheetEl.getBoundingClientRect().height || 520;
      const ratio = Math.min(1, currentDy / sheetH);
      backdropEl.style.opacity = String(Math.max(0.12, 1 - ratio * 0.88).toFixed(3));
      if (appShellEl && !prefersReducedMotion()) {
        const scale = 0.96 + ratio * 0.04;
        const ty = (1 - ratio) * 4;
        const rad = (1 - ratio) * 18;
        appShellEl.style.transform = `scale(${scale.toFixed(4)}) translate3d(0, ${ty.toFixed(2)}px, 0)`;
        appShellEl.style.borderRadius = `${rad.toFixed(1)}px`;
      }
    }
  }

  function endDrag(cancelled = false) {
    pendingBodyGesture = false;
    if (!dragging) return;
    dragging = false;
    sheetEl.classList.remove('dragging');
    if (appShellEl) appShellEl.classList.remove('dragging-sheet');

    const dt = Math.max(16, performance.now() - startTime);
    const velocity = currentDy / dt; // px/ms
    const sheetH = sheetEl.getBoundingClientRect().height || 420;
    if (!cancelled && (currentDy > sheetH * 0.24 || velocity > 0.5)) {
      close();
    } else {
      clearInlineStyles();
    }
  }

  // 1. Always-draggable handle & sticky header zones
  const directTargets = [handleEl, extraDragEl].filter(Boolean);
  if (directTargets.length === 0) directTargets.push(sheetEl);

  for (const dragTarget of directTargets) {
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
        appShellEl?.classList.add('dragging-sheet');
      },
      { passive: true }
    );

    dragTarget.addEventListener(
      'touchmove',
      (e) => {
        if (!dragging) return;
        applyDragFrame(e.touches[0].clientY - startY);
      },
      { passive: true }
    );

    dragTarget.addEventListener('touchend', () => endDrag(false), { passive: true });
    dragTarget.addEventListener('touchcancel', () => endDrag(true), { passive: true });
  }

  // 2. Native iOS scroll-top handoff on sheet body (pulling down when scrolled to top dismisses sheet!)
  if (bodyEl) {
    bodyEl.addEventListener(
      'touchstart',
      (e) => {
        if (!isOpen || dragging || e.touches.length !== 1) return;
        if (e.target.closest('input, select, textarea')) return;
        if (bodyEl.scrollTop <= 1) {
          pendingBodyGesture = true;
          startY = e.touches[0].clientY;
          startX = e.touches[0].clientX;
          currentDy = 0;
          startTime = performance.now();
        }
      },
      { passive: true }
    );

    bodyEl.addEventListener(
      'touchmove',
      (e) => {
        if (dragging && pendingBodyGesture) {
          const dy = e.touches[0].clientY - startY;
          if (dy > 0) e.preventDefault();
          applyDragFrame(Math.max(0, dy));
          return;
        }
        if (!pendingBodyGesture) return;
        const dy = e.touches[0].clientY - startY;
        const dx = Math.abs(e.touches[0].clientX - startX);
        if (dy < -4 || dx > Math.abs(dy) * 1.15 || bodyEl.scrollTop > 1) {
          // User is scrolling content normally — hand off cleanly to native scroll
          pendingBodyGesture = false;
          return;
        }
        if (dy > 8) {
          dragging = true;
          startY = e.touches[0].clientY;
          startTime = performance.now();
          sheetEl.classList.add('dragging');
          appShellEl?.classList.add('dragging-sheet');
          e.preventDefault();
        }
      },
      { passive: false }
    );

    bodyEl.addEventListener('touchend', () => endDrag(false), { passive: true });
    bodyEl.addEventListener('touchcancel', () => endDrag(true), { passive: true });
  }

  return { open, close, isOpen: () => isOpen };
}
