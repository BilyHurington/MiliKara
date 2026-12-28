// Retry candidates of the selected line and local reruns of the current result.
// Neither is ever applied automatically: the user listens, compares and adopts.

import { Eye, EyeOff, GitCompareArrows, Play, Sparkles } from 'lucide-react';
import { api } from '@/lib/api';
import { fmtMs, fmtRelative } from '@/lib/format';
import type { AlignmentResult, Candidate, UnitTiming } from '@/lib/types';
import { player } from '@/audio/player';
import { revealOnWaveform } from '@/audio/waveformRef';
import { ppath, refreshProject, run, toast, useApp, useResultById } from '@/store/app';
import { forgetEdits } from '@/store/edits';
import { Badge, Button, EmptyState, IconButton, Tip } from '@/components/ui';
import { unitsRange } from './helpers';

function validTimings(parent: AlignmentResult, lineId: string, units: UnitTiming[], replaceLocked = false) {
  const target = parent.units.filter((u) => u.line_id === lineId);
  if (units.length === 0 || units.length !== target.length) return false;
  const merged = units.map((u, i) => !replaceLocked && target[i].manual?.locked ? target[i] : u);
  const ordered = (items: UnitTiming[]) => items.every((u, i) => u.start_ms !== null && u.end_ms !== null
    && u.start_ms >= (items[i - 1]?.end_ms ?? 0) && u.end_ms > u.start_ms);
  return ordered(units) && ordered(merged) && units.every((u, i) =>
    u.line_id === lineId && u.unit_id === target[i].unit_id && u.status === 'ok');
}

function listen(units: { start_ms: number | null; end_ms: number | null }[]) {
  const r = unitsRange(units);
  if (!r) return toast('info', '没有可试听的时间');
  revealOnWaveform(r[0], r[1]);
  player.playRange(r[0], r[1], { loop: true, padMs: 250 });
}

async function adopt(rid: string, body: { line_ids: (string | null)[] } & Record<string, unknown>, what: string) {
  const overrideLocked = body.override_locked === true;
  await run(async () => {
    await api.post<AlignmentResult>(ppath(`/results/${rid}/adopt`), body);
    // the adopted lines got new times: older undo steps for their units would now undo the wrong thing
    forgetEdits(rid, body.line_ids.filter((x): x is string => !!x));
    await refreshProject();
    toast('ok', `已采用${what}`, overrideLocked
      ? '本行原有人工锁定时间已替换，历史仍保留；采用不能用撤销还原，可再次手动修改'
      : '人工锁定的单元保持不变；采用不能用撤销还原，可再次采用或手动修改');
  }, '采用失败');
}

export function CandidatesPanel({ result, lineId }: { result: AlignmentResult; lineId: string }) {
  const candidateId = useApp((s) => s.candidateId);
  const cands = result.candidates.filter((c) => c.line_id === lineId);
  if (!cands.length) {
    return <div className="rounded-xl border border-dashed border-line-strong px-4 py-5 text-center text-xs text-muted">本行没有保留的候选</div>;
  }
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted">候选明显分歧时保留在这里供人工试听，不会取平均时间，也不会自动替换。</p>
      {cands.map((c) => <CandidateRow key={c.id} c={c} result={result} shown={candidateId === c.id} />)}
    </div>
  );
}

function CandidateRow({ c, result, shown }: { c: Candidate; result: AlignmentResult; shown: boolean }) {
  const range = unitsRange(c.units);
  const summary = Object.entries(c.summary ?? {}).filter(([, v]) => typeof v !== 'object').slice(0, 4);
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-xl border border-line px-3 py-2.5">
      <Sparkles className="size-4 shrink-0 text-fuchsia-500" />
      <div className="min-w-0 flex-1">
        <div className="text-[13px] font-medium">{c.label}</div>
        <div className="tabular mt-0.5 font-mono text-[11px] text-muted">
          {range ? `${fmtMs(range[0])} – ${fmtMs(range[1])}` : '无时间'}
          {summary.map(([k, v]) => <span key={k} className="ml-2">{k}: {String(v)}</span>)}
        </div>
      </div>
      <IconButton size="xs" label="循环试听候选" onClick={() => listen(c.units)} disabled={!range}><Play className="size-3 fill-current" /></IconButton>
      <Button size="xs" variant={shown ? 'soft' : 'ghost'} icon={shown ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
        onClick={() => useApp.setState({ candidateId: shown ? null : c.id, compareWithId: null })}>
        {shown ? '隐藏对比' : '在波形上对比'}
      </Button>
      <Button size="xs" variant="outline" disabled={result.stale || !validTimings(result, c.line_id, c.units)}
        onClick={() => void adopt(result.id, { candidate_id: c.id, line_ids: [c.line_id] }, `候选「${c.label}」`)}>
        采用
      </Button>
    </div>
  );
}

/** Partial results produced by local reruns of the current result. */
export function RerunsPanel({ result, lineId }: { result: AlignmentResult; lineId: string | null }) {
  const view = useApp((s) => s.pv?.view);
  const compareWithId = useApp((s) => s.compareWithId);
  const reruns = (view?.results ?? []).filter((r) => r.parent_result_id === result.id && !r.coverage.full)
    .sort((a, b) => b.created.localeCompare(a.created));
  if (!reruns.length) {
    return (
      <EmptyState
        className="py-8"
        icon={<GitCompareArrows className="size-5" />}
        title="还没有局部重跑"
        description="勾选左侧的行后点击“局部重跑所选行”。重跑只生成新的局部结果，采用需手动确认。"
      />
    );
  }
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted">普通重跑保留人工锁定时间。采用按边界重排的结果会替换本行全部时间，保留修改历史。</p>
      {reruns.map((r) => (
        <RerunRow key={r.id} rid={r.id} parent={result} lineId={lineId} comparing={compareWithId === r.id} created={r.created} stale={r.stale} />
      ))}
    </div>
  );
}

function RerunRow({ rid, parent, lineId, comparing, created, stale }: {
  rid: string; parent: AlignmentResult; lineId: string | null; comparing: boolean; created: string; stale: boolean;
}) {
  const r = useResultById(rid);
  if (!r) return null;
  const lines = r.coverage.line_ids.length ? r.coverage.line_ids : [...new Set(r.units.map((u) => u.line_id))];
  const hasLine = !!lineId && lines.includes(lineId);
  const lineUnits = hasLine ? r.units.filter((u) => u.line_id === lineId) : [];
  const timing = r.lines.find((l) => l.line_id === lineId);
  const reassignsLine = !!lineId && (r.stats.force_realign_line_ids as string[] | undefined)?.includes(lineId) === true;
  const valid = !!lineId && timing?.status === 'ok' && validTimings(parent, lineId, lineUnits, reassignsLine)
    && timing.start_ms === lineUnits[0].start_ms && timing.end_ms === lineUnits.at(-1)?.end_ms;
  const failed = r.units.filter((u) => u.status !== 'ok').length;
  return (
    <div className="rounded-xl border border-line px-3 py-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <GitCompareArrows className="size-4 text-cyan-500" />
        <span className="text-[13px] font-medium">局部重跑 · {fmtRelative(created)}</span>
        <Badge>{lines.length} 行</Badge>
        {reassignsLine && <Badge tone="accent">按边界重排</Badge>}
        {failed > 0 && <Badge tone="danger">{failed} 无时间</Badge>}
        {stale && <Badge tone="warn">已过期</Badge>}
        <div className="ml-auto flex gap-1.5">
          <Button size="xs" variant={comparing ? 'soft' : 'ghost'} icon={comparing ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
            onClick={() => useApp.setState({ compareWithId: comparing ? null : rid, candidateId: null })}>
            {comparing ? '隐藏对比' : '对比'}
          </Button>
        </div>
      </div>
      {hasLine ? (
        <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-surface-2/60 px-2.5 py-2">
          <span className="text-xs text-muted">本行重跑结果</span>
          <span className="tabular font-mono text-xs">
            {(() => { const x = unitsRange(lineUnits); return x ? `${fmtMs(x[0])} – ${fmtMs(x[1])}` : '无时间'; })()}
          </span>
          <IconButton size="xs" label="循环试听重跑结果" onClick={() => listen(lineUnits)}><Play className="size-3 fill-current" /></IconButton>
          <Tip content={parent.stale || stale ? '结果已过期，不能采用'
            : !valid ? timing?.reason || '重跑失败、时间不完整或与锁定时间冲突，不能采用'
            : reassignsLine ? '用重跑结果替换本行所有单元的时间（含原人工锁定）'
              : '把本行未锁定单元的时间替换为重跑结果'}>
            <span className="ml-auto">
              <Button size="xs" variant="outline" disabled={parent.stale || stale || !valid}
                onClick={() => void adopt(parent.id, {
                  from_result_id: rid, line_ids: [lineId], ...(reassignsLine ? { override_locked: true } : {}),
                }, reassignsLine ? '按边界重排结果' : '重跑结果')}>
                {reassignsLine ? '采用并替换人工时间' : '采用重跑结果'}
              </Button>
            </span>
          </Tip>
        </div>
      ) : (
        <div className="mt-1.5 text-xs text-muted">不包含当前选中的行；在左侧选择重跑过的行即可试听和采用。</div>
      )}
    </div>
  );
}
