import { useState } from 'react';
import { Button, Card, CardBody, CardHeader, Select } from '@/components/ui';
import { cn, fmtMs } from '@/lib/format';
import { retimeLine } from '@/store/edits';
import type { LineStats } from './helpers';

type Timed = LineStats & { start: number; end: number };
type Drag = { id: string; x: number; scale: number; delta: number; pointer: number };

function limit(rows: Timed[], row: Timed, duration: number, delta: number) {
  // A part may sing over another part. Within a part allow existing overlaps to shrink.
  let min = -row.start, max = duration - row.end;
  for (const other of rows) {
    if (other === row || other.line.voice !== row.line.voice) continue;
    if (other.start < row.start || (other.start === row.start && other.index < row.index)) {
      min = Math.max(min, Math.min(0, other.end - row.start));
    } else {
      max = Math.min(max, Math.max(0, other.start - row.end));
    }
  }
  return Math.max(min, Math.min(max, Math.round(delta)));
}

export function VoiceTimeline({ stats, selected, onSelect, duration, stale, resultId }: {
  stats: LineStats[]; selected: string | null; onSelect: (id: string) => void;
  duration: number; stale: boolean; resultId: string;
}) {
  const [zoom, setZoom] = useState(12000);
  const [drag, setDrag] = useState<Drag | null>(null);
  const [saving, setSaving] = useState(false);
  const voices = [...new Set(stats.map((s) => s.line.voice))];
  if (voices.length < 2) return null;
  const rows = stats.filter((s): s is Timed => s.start !== null && s.end !== null && s.end > s.start);
  const active = rows.find((s) => s.line.id === selected);
  const length = duration || Math.max(1, ...rows.map((s) => s.end));
  const span = Math.min(zoom || length, length);
  const center = active ? (active.start + active.end) / 2 : 0;
  const left = Math.max(0, Math.min(length - span, center - span / 2));
  const percent = (ms: number) => (ms - left) / span * 100;
  const move = async (row: Timed, delta: number) => {
    if (stale || saving || !delta) return;
    setSaving(true);
    try { await retimeLine(row.line.id, row.start + delta, null, resultId); }
    finally { setSaving(false); }
  };
  const offset = (row: Timed, x: number) => !drag || Math.abs(x - drag.x) < 3
    ? 0 : limit(rows, row, length, (x - drag.x) * drag.scale);

  return <Card>
    <CardHeader title="声部时间轴" description="点击歌词切换底部波形的声部。拖动整行会锁定该行时间，可撤销。"
      actions={<Select aria-label="时间轴范围" value={zoom} onChange={(e) => setZoom(Number(e.target.value))}>
        <option value={12000}>附近 12 秒</option><option value={30000}>附近 30 秒</option><option value={0}>全曲</option>
      </Select>} />
    <CardBody className="space-y-2">
      <div className="ml-24 flex justify-between font-mono text-xs text-muted">
        {[0, 0.5, 1].map((f) => <span key={f}>{fmtMs(left + span * f)}</span>)}
      </div>
      {voices.map((voice) => <div key={voice} className="flex items-center gap-2">
        <span className="w-[5.5rem] shrink-0 truncate text-sm" title={voice}>{voice === 'main' ? '主声部' : voice}</span>
        <div className="relative h-10 flex-1 overflow-hidden rounded-lg bg-surface-2">
          {rows.filter((s) => s.line.voice === voice && s.end > left && s.start < left + span).map((s) => {
            const id = s.line.id;
            const delta = drag?.id === id ? drag.delta : 0;
            const title = `${voice} · 第 ${s.index + 1} 行 ${s.line.text}  ${fmtMs(s.start + delta)} – ${fmtMs(s.end + delta)}`;
            return <button key={id} type="button" aria-label={title} title={title} aria-pressed={selected === id}
              className={cn('absolute inset-y-1 touch-none select-none truncate rounded-md border border-surface px-1 text-left text-xs',
                selected === id ? 'bg-accent text-accent-fg' : 'bg-accent-soft text-fg hover:underline',
                !stale && 'cursor-grab active:cursor-grabbing', drag?.id === id && 'z-10')}
              style={{ left: Math.max(0, percent(s.start + delta)) + '%',
                width: Math.max(0, Math.min(100, percent(s.end + delta)) - Math.max(0, percent(s.start + delta))) + '%' }}
              onClick={() => onSelect(id)}
              onPointerDown={(e) => {
                if (stale || saving || drag || e.button !== 0) return;
                const width = e.currentTarget.parentElement!.getBoundingClientRect().width;
                if (!width) return;
                e.currentTarget.setPointerCapture(e.pointerId);
                setDrag({ id, pointer: e.pointerId, x: e.clientX, scale: span / width, delta: 0 });
              }}
              onPointerMove={(e) => {
                if (drag?.id === id && drag.pointer === e.pointerId) setDrag({ ...drag, delta: offset(s, e.clientX) });
              }}
              onLostPointerCapture={() => setDrag(null)}
              onPointerCancel={() => setDrag(null)}
              onPointerUp={(e) => {
                if (drag?.id !== id || drag.pointer !== e.pointerId) return;
                const d = offset(s, e.clientX);
                setDrag(null);
                if (d) {
                  onSelect(id);
                  void move(s, d);
                }
              }}>{s.line.text}</button>;
          })}
        </div>
      </div>)}
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
        {[-50, 50].map((d) => <Button key={d} size="xs" disabled={!active || stale || saving || !!drag || limit(rows, active, length, d) !== d}
          onClick={() => active && void move(active, d)}>{d < 0 ? '前移' : '后移'} 50 毫秒</Button>)}
        {stale ? '结果已过期，重新对齐后可调整' : drag ? `平移 ${drag.delta} 毫秒` :
          active ? `第 ${active.index + 1} 行 · ${fmtMs(active.start)} – ${fmtMs(active.end)}` : '请选择已有时间的歌词行'}
      </div>
    </CardBody>
  </Card>;
}
