// The run log: a floating window (drag its title bar, resize from the corner) with two
// views — job progress, and the service's own terminal output.

import { GripVertical, MoveDiagonal2, ScrollText, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Badge, ConfirmButton, IconButton, Progress, Segmented } from '@/components/ui';
import { DiagnosticsButton } from '@/components/DiagnosticsButton';
import { errorHint } from '@/lib/errorHints';
import { cn, fmtRelative } from '@/lib/format';
import type { Job } from '@/lib/types';
import { cancelJob, isOpenProject, JOB_LABELS, projectName, run, useApp } from '@/store/app';
import { TerminalLog } from './TerminalLog';

const MIN_W = 360;
const MIN_H = 280;
const STORE_KEY = 'milikara.logpanel';

interface Box { x: number; y: number; w: number; h: number }

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi));

function defaultBox(): Box {
  const w = clamp(680, MIN_W, window.innerWidth - 16);
  const h = clamp(560, MIN_H, window.innerHeight - 96);
  return { x: Math.max(8, window.innerWidth - w - 16), y: 64, w, h };
}

/** The last position and size, kept inside the window (a smaller screen since then still fits). */
function loadBox(): Box {
  const fallback = defaultBox();
  let saved: Partial<Box> | null = null;
  try {
    saved = JSON.parse(localStorage.getItem(STORE_KEY) ?? 'null');
  } catch { /* ignore a damaged value */ }
  const num = (v: unknown, alt: number) => (typeof v === 'number' && Number.isFinite(v) ? v : alt);
  const w = clamp(num(saved?.w, fallback.w), MIN_W, Math.max(MIN_W, window.innerWidth - 16));
  const h = clamp(num(saved?.h, fallback.h), MIN_H, Math.max(MIN_H, window.innerHeight - 16));
  return {
    w, h,
    x: clamp(num(saved?.x, fallback.x), 8, Math.max(8, window.innerWidth - w - 8)),
    y: clamp(num(saved?.y, fallback.y), 4, Math.max(4, window.innerHeight - 48)),
  };
}

export function LogIndicator() {
  const jobs = Object.values(useApp((s) => s.jobs));
  const live = jobs.filter((j) => j.status === 'queued' || j.status === 'running');
  const [open, setOpen] = useState(false);
  return (
    <>
      <button aria-label="运行日志与进度" aria-expanded={open} title="运行日志：任务进度，以及服务终端的输出（窗口可拖动）"
        onClick={() => setOpen((o) => !o)}
        className={cn('focus-ring flex h-8 items-center gap-1.5 rounded-lg px-2.5 text-xs font-medium transition',
          live.length || open ? 'bg-accent-soft text-accent' : 'text-muted hover:bg-surface-2 hover:text-fg')}>
        {live.length ? (
          <span className="relative flex size-2">
            <span className="absolute inline-flex size-full animate-ping rounded-full bg-accent opacity-60" />
            <span className="relative inline-flex size-2 rounded-full bg-accent" />
          </span>
        ) : <ScrollText className="size-4" />}
        <span className="hidden md:inline">Log</span>
        {live.length > 0 && <span className="tabular rounded-full bg-accent px-1.5 text-[10px] font-semibold text-accent-fg">{live.length}</span>}
      </button>
      {open && createPortal(<LogPanel onClose={() => setOpen(false)} />, document.body)}
    </>
  );
}

type DragState = { mode: 'move' | 'size'; id: number; dx: number; dy: number; from: Box };

function LogPanel({ onClose }: { onClose: () => void }) {
  const [box, setBox] = useState<Box>(loadBox);
  const [tab, setTab] = useState<'jobs' | 'terminal'>('jobs');
  const panel = useRef<HTMLDivElement>(null);
  const drag = useRef<DragState | null>(null);

  useEffect(() => {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(box)); } catch { /* private mode */ }
  }, [box]);

  useEffect(() => { panel.current?.focus(); }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  useEffect(() => {
    const fit = () => setBox((b) => {
      const w = clamp(b.w, MIN_W, Math.max(MIN_W, window.innerWidth - 16));
      const h = clamp(b.h, MIN_H, Math.max(MIN_H, window.innerHeight - 16));
      return { w, h, x: clamp(b.x, 8, Math.max(8, window.innerWidth - w - 8)), y: clamp(b.y, 4, Math.max(4, window.innerHeight - 48)) };
    });
    window.addEventListener('resize', fit);
    return () => window.removeEventListener('resize', fit);
  }, []);

  const start = (mode: DragState['mode']) => (e: React.PointerEvent) => {
    if (e.button !== 0) return;
    if (mode === 'move' && (e.target as HTMLElement).closest('button')) return;  // the tabs / close button
    drag.current = { mode, id: e.pointerId, dx: e.clientX - box.x, dy: e.clientY - box.y, from: box };
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
    e.preventDefault();
  };

  const move = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    if (d.mode === 'move') {
      setBox({
        ...d.from,
        x: clamp(e.clientX - d.dx, 8, Math.max(8, window.innerWidth - d.from.w - 8)),
        y: clamp(e.clientY - d.dy, 4, Math.max(4, window.innerHeight - 48)),
      });
    } else {
      setBox({
        ...d.from,
        w: clamp(e.clientX - d.from.x, MIN_W, window.innerWidth - d.from.x - 8),
        h: clamp(e.clientY - d.from.y, MIN_H, window.innerHeight - d.from.y - 8),
      });
    }
  };

  const end = (e: React.PointerEvent) => {
    if (drag.current?.id === e.pointerId) drag.current = null;
  };

  return (
    <div ref={panel} role="dialog" aria-label="运行日志" tabIndex={-1} style={{ left: box.x, top: box.y, width: box.w, height: box.h }}
      className="fixed z-50 flex flex-col overflow-hidden rounded-xl border border-line bg-surface shadow-[var(--shadow-pop)] outline-none">
      <div onPointerDown={start('move')} onPointerMove={move} onPointerUp={end} onPointerCancel={end}
        className="flex cursor-move touch-none select-none items-center gap-2 border-b border-line px-3 py-2">
        <GripVertical className="size-4 shrink-0 text-subtle" aria-hidden />
        <Segmented size="sm" label="日志视图" value={tab} onChange={setTab}
          options={[{ value: 'jobs', label: '任务进度' }, { value: 'terminal', label: '终端日志' }]} />
        <span className="hidden min-w-0 truncate text-[11px] text-subtle sm:inline">
          {tab === 'jobs' ? '进行中的操作与最近完成' : '服务进程的控制台输出'}
        </span>
        <span className="ml-auto flex shrink-0 items-center gap-1">
          <IconButton label="关闭运行日志（Esc）" onClick={onClose}><X className="size-4" /></IconButton>
        </span>
      </div>
      <div className={cn('min-h-0 flex-1 p-2', tab === 'terminal' ? 'flex flex-col' : 'overflow-auto')}>
        {tab === 'terminal' ? <TerminalLog /> : <JobsView />}
      </div>
      <div onPointerDown={start('size')} onPointerMove={move} onPointerUp={end} onPointerCancel={end}
        className="absolute right-0 bottom-0 grid size-5 cursor-nwse-resize touch-none place-items-center text-subtle hover:text-fg"
        aria-hidden>
        <MoveDiagonal2 className="size-3" />
      </div>
    </div>
  );
}

/** 进行中的操作与最近完成（本地服务内存里的记录）. */
function JobsView() {
  const jobs = Object.values(useApp((s) => s.jobs));
  const history = useApp((s) => s.jobHistory);
  const pid = useApp((s) => s.pid);
  const inProject = useApp((s) => !!s.pv);
  const live = jobs.filter((j) => j.status === 'queued' || j.status === 'running');
  const recent = Object.values(history)
    .filter((j) => !jobs.some((x) => x.id === j.id) && !['queued', 'running'].includes(j.status))
    .filter((j) => (pid ? j.project_id === pid : true))
    .sort((a, b) => (b.finished ?? b.created).localeCompare(a.finished ?? a.created))
    .slice(0, 8);
  return (
    <>
      <div className="flex items-center justify-between px-2 pt-1 pb-2">
        <span className="text-xs font-semibold text-muted">进行中</span>
        <span className="text-[11px] text-subtle">{inProject ? '当前项目与其他操作' : ''}</span>
      </div>
      {live.length === 0 ? (
        <div className="rounded-lg border border-dashed border-line-strong px-3 py-4 text-center text-xs text-muted">
          现在没有进行中的操作。对齐、分离、生成视频等会在这里显示进度。
        </div>
      ) : (
        <div className="space-y-1">
          {live.map((j) => <JobRow key={j.id} j={j} />)}
        </div>
      )}
      <div className="mt-3 flex items-center justify-between border-t border-line px-2 pt-2 pb-1">
        <span className="text-xs font-semibold text-muted">最近</span>
        <span className="text-[11px] text-subtle">本地服务内存中的记录</span>
      </div>
      {recent.length === 0 ? (
        <div className="px-3 py-3 text-xs text-subtle">还没有完成的操作。</div>
      ) : (
        <div className="space-y-1">
          {recent.map((j) => <JobRow key={j.id} j={j} />)}
        </div>
      )}
      <div className="mt-2 border-t border-line px-2 pt-2 text-[11px] leading-4 text-subtle">
        任务在本地服务中运行；关闭页面后仍会继续，回来后这里会恢复进度。较长的对齐在 CPU 上可能要几分钟。
      </div>
    </>
  );
}

function JobRow({ j }: { j: Job }) {
  const live = j.status === 'queued' || j.status === 'running';
  return (
    <div className="rounded-lg px-2 py-2 hover:bg-surface-2">
      <div className="flex flex-wrap items-center gap-2 text-[13px]">
        <span className="font-medium">{j.label ?? JOB_LABELS[j.kind] ?? j.kind}</span>
        {j.project_id && !isOpenProject(j.project_id) && (
          <span className="max-w-32 truncate text-xs text-muted" title={projectName(j.project_id) ?? undefined}>· {projectName(j.project_id) ?? '其他项目'}</span>
        )}
        <Badge tone={{ queued: 'neutral', running: 'accent', succeeded: 'ok', failed: 'danger', cancelled: 'neutral' }[j.status] as any}>
          {{ queued: '排队中', running: '运行中', succeeded: '完成', failed: '失败', cancelled: '已取消' }[j.status]}
        </Badge>
        {live && (
          <span className="ml-auto flex items-center gap-1.5">
            <span className="tabular text-[11px] text-muted">{Math.round(j.progress * 100)}%</span>
            <ConfirmButton size="xs" variant="ghost" aria-label={`取消${j.label ?? ''}`} icon={<X className="size-3.5" />}
              question="取消这个操作？" confirmLabel="取消操作" keepLabel="继续" onConfirm={() => void run(() => cancelJob(j.id))} />
          </span>
        )}
      </div>
      {live && <Progress value={j.progress} className="mt-2" label={`${j.label ?? j.kind}进度`} />}
      <div className={cn('mt-1 line-clamp-2 text-xs break-words', j.status === 'failed' ? 'text-danger' : 'text-muted')} title={j.error ?? j.message}>
        {j.error ?? (j.message || '—')}
      </div>
      <div className="mt-0.5 text-[11px] text-subtle">
        {live ? `开始于 ${fmtRelative(j.created)}` : `结束于 ${fmtRelative(j.finished ?? j.created)}`}
      </div>
      {j.status === 'failed' && (
        <div className="mt-1 space-y-1">
          {errorHint(j.error) && <div className="text-xs text-muted">{errorHint(j.error)}</div>}
          <DiagnosticsButton jobId={j.id} />
        </div>
      )}
    </div>
  );
}
