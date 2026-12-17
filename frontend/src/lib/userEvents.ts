// User actions from the web UI (button clicks, choices) are sent to the local service
// so they show up in Log → 终端日志 alongside job lines.  Only labels and choices are
// recorded — never text typed into inputs.

export interface UserEvent {
  action: string;
  label: string;
  context: string;
}

const MAX_LABEL = 80;
const BATCH_SIZE = 20;

const clean = (v: string | null | undefined, limit = MAX_LABEL) => (v ?? '').replace(/\s+/g, ' ').trim().slice(0, limit);

const CLICKABLE = 'button, a[href], [role="button"], [role="radio"], [role="switch"], [role="tab"], [role="menuitem"], [role="option"]';

export function installUserEventLogging(doc: Document = document, flushDelayMs = 300): () => void {
  const queue: UserEvent[] = [];
  let timer: ReturnType<typeof setTimeout> | null = null;

  const flush = () => {
    if (timer !== null) { clearTimeout(timer); timer = null; }
    if (!queue.length) return;
    const events = queue.splice(0, BATCH_SIZE);
    try {
      void fetch('/api/logs/events', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ events }),
        keepalive: true,
      }).catch(() => undefined);
    } catch { /* logging must never break the UI */ }
    if (queue.length && timer === null) timer = setTimeout(flush, flushDelayMs);
  };

  const enqueue = (ev: UserEvent) => {
    queue.push(ev);
    if (queue.length >= BATCH_SIZE) flush();
    else if (timer === null) timer = setTimeout(flush, flushDelayMs);
  };

  const labelOf = (el: Element): string => {
    const aria = clean(el.getAttribute('aria-label'));
    if (aria) return aria;
    const text = clean(el.textContent);
    if (text) return text;
    return clean(el.getAttribute('title'));
  };

  const contextOf = (el: Element): string => {
    let where = '';
    const dialog = el.closest('[role="dialog"]');
    if (dialog) {
      const titleId = dialog.getAttribute('aria-labelledby');
      const title = clean(
        (titleId ? doc.getElementById(titleId)?.textContent : '')
        || dialog.getAttribute('aria-label')
        || dialog.querySelector('h1, h2, h3')?.textContent,
      );
      where = title ? `对话框：${title}` : '';
    } else {
      const page = clean(doc.querySelector('main h1, h1, main h2, main h3')?.textContent);
      where = page ? `页面：${page}` : '';
    }
    const group = el.closest('[role="radiogroup"], [role="group"]');
    let groupName = '';
    if (group) {
      groupName = clean(group.getAttribute('aria-label'));
      if (!groupName) {
        const id = group.getAttribute('aria-labelledby');
        groupName = id ? clean(doc.getElementById(id)?.textContent) : '';
      }
    }
    return [where, groupName].filter(Boolean).join(' · ');
  };

  const onClick = (e: Event) => {
    const target = e.target instanceof Element ? e.target : null;
    if (!target) return;
    const el = target.closest(CLICKABLE);
    if (!el) return;
    let label = labelOf(el);
    const wrappingLabel = el.closest('label');
    if (!label && wrappingLabel) label = labelOf(wrappingLabel);
    if (!label) return;
    enqueue({ action: el.matches('a[href]') ? '点击链接' : '点击', label, context: contextOf(el) });
  };

  const selectLabel = (el: HTMLSelectElement): string => {
    const aria = clean(el.getAttribute('aria-label'));
    if (aria) return aria;
    const byFor = el.id
      ? Array.from(doc.querySelectorAll('label[for]')).find((l) => l.getAttribute('for') === el.id) ?? null
      : null;
    const label = byFor ?? el.closest('label');
    if (label) {
      const first = clean(label.querySelector(':scope > span')?.textContent);
      if (first) return first;
      const text = clean(label.getAttribute('aria-label'));
      if (text) return text;
    }
    return clean(el.getAttribute('name')) || '下拉框';
  };

  const onChange = (e: Event) => {
    const el = e.target instanceof Element ? e.target : null;
    if (!el) return;
    if (el instanceof HTMLSelectElement) {
      const choice = clean(el.selectedOptions?.[0]?.textContent) || clean(el.value);
      if (!choice) return;
      enqueue({ action: '选择', label: `${selectLabel(el)} → ${choice}`, context: contextOf(el) });
      return;
    }
    if (el instanceof HTMLInputElement && (el.type === 'checkbox' || el.type === 'radio')) {
      const label = clean(el.getAttribute('aria-label'))
        || labelOf(el.closest('label') ?? el);
      if (!label) return;
      const action = el.type === 'radio' ? '选择' : (el.checked ? '勾选' : '取消勾选');
      enqueue({ action, label, context: contextOf(el) });
    }
  };

  const onVisibility = () => { if (doc.hidden) flush(); };
  doc.addEventListener('click', onClick, true);
  doc.addEventListener('change', onChange, true);
  doc.addEventListener('visibilitychange', onVisibility);
  doc.defaultView?.addEventListener('pagehide', flush);

  return () => {
    if (timer !== null) { clearTimeout(timer); timer = null; }
    doc.removeEventListener('click', onClick, true);
    doc.removeEventListener('change', onChange, true);
    doc.removeEventListener('visibilitychange', onVisibility);
    doc.defaultView?.removeEventListener('pagehide', flush);
  };
}
